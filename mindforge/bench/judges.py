# -*- coding: utf-8 -*-
"""评分器（pipeline 第三段：候选答案 vs 金标准）。

- DeterministicJudge — 零成本：must_have 关键词在答案中全命中
  记满分（10），否则 1 分。correct = score >= 9。答案为空记 1 分。
- LLMJudge — OpenAI 兼容判官，1-10 分，**>=9 记正确**——与
  MindForge v6.5.12 LoCoMo 全量报告（58.4%）同一口径。

双指标说明：评测同时产出「检索层」指标（Recall@K / MRR@K，
基于 must_have 在片段中的命中）与「答案层」指标（acc / 均分）。
冒烟集两条都有；LoCoMo 只有金标准答案，检索层指标在报告中
标注为不可用（null），不做假设。
"""
import json
import re
import time
import urllib.request
from typing import Any, Dict, List, Protocol

JUDGE_PROMPT = """你是评测判官。根据金标准答案给系统生成的答案打分。

问题：{q}
金标准答案：{gold}
系统生成答案：{pred}

评分标准（1-10 整数）：
- 10：完全正确（含时间/数量等细节全对）
- 7-9：核心正确但有细节瑕疵或表述含糊
- 4-6：部分正确
- 1-3：错误或未回答

只输出一个整数分数。"""

LLM_ERROR = "__LLM_ERROR__"


def parse_score(raw: str) -> int:
    """只接受协议规定的单个整数，0 标记无效响应。"""
    value = raw.strip()
    return int(value) if re.fullmatch(r"(?:[1-9]|10)", value) else 0


# v6.9.36：核验器标签协议。
VERIFY_LABELS = ("SUPPORTED", "DERIVED", "UNSUPPORTED")

_LABEL_NOISE = ("`*_ \t\r\n.,;:!?\"'()[]<>"
                "，。、；：！？（）【】“”‘’")


def parse_label(raw: str):
    """把核验器回包归一化成三档标签之一，无法识别时返回 None。

    v6.9.36 修复：此前调用方用严格集合匹配 ``raw in {"SUPPORTED", ...}``，
    而不同厂商会在标签外加 markdown 粗体（``**SUPPORTED**``）、反引号、
    句号或大小写差异。严格匹配把这类回包判成无效响应，在断点续跑的
    评测管线里等于**永久丢题**——重跑回包相同，该题永远不会补齐。
    GLM-4-Flash 实测即回 ``**SUPPORTED**``，一次全量跑丢 5/1986 题。

    只取首个 token 归一化，不做全文搜索：全文搜索会把
    ``not SUPPORTED`` 误判成 SUPPORTED，安全性优先。
    """
    text = (raw or "").strip()
    if not text:
        return None
    text = text.strip(_LABEL_NOISE)
    if not text:
        return None
    token = re.split(r"[\s,，、]+", text)[0].strip(_LABEL_NOISE).upper()
    return token if token in VERIFY_LABELS else None


def _require_http_url(url: str) -> str:
    """只接受 http(s) 端点，避免 urllib 支持的 file:// 等协议被误用。"""
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"接口地址必须以 http:// 或 https:// 开头：{url!r}")
    return url


class BaseJudge(Protocol):
    name: str

    def score(self, item: Dict[str, Any], pred: str,
              chunks: List[Dict[str, Any]]) -> Dict[str, Any]:
        """返回 {score, correct, retrieved, first_hit_rank, ...}。"""

    def close(self) -> None:
        pass


class DeterministicJudge:
    """零成本判官。两种模式自动选择：

    - must_have 非空（smoke 检索式）：关键词全命中记 10 分；
    - must_have 为空（LoCoMo QA 式）：金标准答案子串匹配——
      gold（去空格小写）出现在 pred 中记 10 分。
    """

    name = "deterministic"

    @staticmethod
    def _gold_hit(gold: str, pred_l: str) -> bool:
        g = re.sub(r"\s+", "", (gold or "")).lower()
        if not g:
            return False
        return g in re.sub(r"\s+", "", pred_l)

    def score(self, item: Dict[str, Any], pred: str,
              chunks: List[Dict[str, Any]]) -> Dict[str, Any]:
        must = item.get("must_have") or []
        pred_l = (pred or "").lower()
        if must:
            # 答案层：must_have 全命中 → 10 分
            hit = all(kw.lower() in pred_l for kw in must)
        else:
            # QA 式：金标答案子串匹配
            hit = self._gold_hit(item.get("gold_answer", ""), pred_l)
        ans_score = 10 if hit else 1
        # 检索层（仅 must_have 口径有意义；QA 式记 None 表示不可用）
        chunks_l = [c.get("content", "") or "" for c in chunks]
        if must:
            concat_l = "\n".join(chunks_l).lower()
            retrieved = all(kw.lower() in concat_l for kw in must)
            first_rank = 0
            if retrieved:
                for i, t in enumerate(chunks_l, start=1):
                    if all(kw.lower() in t.lower() for kw in must):
                        first_rank = i
                        break
                if first_rank == 0:
                    first_rank = len(chunks_l)  # 跨片段聚合命中，记 K
        else:
            retrieved = None
            first_rank = 0
        return {"score": ans_score, "correct": hit,
                "retrieved": retrieved, "first_hit_rank": first_rank}

    def close(self) -> None:
        pass


class LLMJudge:
    """LLM 判官：1-10 分，>=9 记正确（v6.5.12 同源口径）。"""

    name = "llm"

    def __init__(self, api_key: str, base_url: str = "https://api.deepseek.com",
                 model: str = "deepseek-chat", max_tokens: int = 16,
                 retries: int = 5) -> None:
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
                    return LLM_ERROR
                time.sleep(3 * (attempt + 1))
        return LLM_ERROR

    def score(self, item: Dict[str, Any], pred: str,
              chunks: List[Dict[str, Any]]) -> Dict[str, Any]:
        gold = item.get("gold_answer")
        if gold is None:
            gold = ""
        raw = self._chat(JUDGE_PROMPT.format(
            q=item["question"], gold=gold,
            pred=(pred or "").strip() or "（未回答）"))
        sc = parse_score(raw or "")
        if not sc:
            raw = LLM_ERROR
        return {"score": sc, "correct": sc >= 9,
                "retrieved": None, "first_hit_rank": 0,
                "judge_raw": raw}

    def close(self) -> None:
        pass


def build_judge(kind: str, **kwargs: Any) -> Any:
    if kind == "deterministic":
        return DeterministicJudge()
    if kind == "llm":
        if not kwargs.get("api_key"):
            raise ValueError("judge=llm 需要 --judge-api-key")
        return LLMJudge(
            api_key=kwargs["api_key"],
            base_url=kwargs.get("judge_base_url") or "https://api.deepseek.com",
            model=kwargs.get("judge_model") or "deepseek-chat")
    raise ValueError(f"未知 judge: {kind}")
