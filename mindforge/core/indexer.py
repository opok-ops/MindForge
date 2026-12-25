"""
MindForge v5.0 索引引擎
支持 TF-IDF、向量索引、FTS5 全文检索
"""

import heapq
import math
import os
import re
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from itertools import islice
from typing import List, Dict, Tuple, Optional
from dataclasses import dataclass


@dataclass
class IndexedDocument:
    """索引文档"""
    doc_id: str
    text: str
    metadata: Dict
    vector: List[float]


class TFIDFVectorizer:
    """TF-IDF 向量化器"""

    def __init__(self):
        self.vocab: Dict[str, int] = {}
        self.idf: Dict[str, float] = {}
        self._df: Dict[str, int] = {}  # v6.4.8: 增量 fit 的精确 df 延续
        self.doc_count: int = 0

    def _tokenize(self, text: str) -> List[str]:
        text = text.lower()
        tokens = []
        for segment in re.findall(r'[a-z0-9]+|[\u4e00-\u9fff]+', text):
            if re.match(r'[\u4e00-\u9fff]', segment):
                if len(segment) <= 2:
                    tokens.append(segment)
                else:
                    for i in range(len(segment) - 1):
                        tokens.append(segment[i:i+2])
            else:
                # v6.9.5 F1：单字符 token 不再丢弃。旧实现 len(segment) > 1
                # 把纯数字/单字母静默丢出索引——"42 号合同"、"plan B"、
                # "3 个孩子" 这类 token 在 TF-IDF 路上永远命中不了，同一
                # 前缀查询全库同分、top-1 排序失真。单字符的噪声由 IDF
                # 自然降权（常见字母 df 高 → idf 低），max_df 剪枝再兜一层。
                tokens.append(segment)
        return tokens

    def fit(self, documents: List[str]):
        self.doc_count = len(documents)
        df = defaultdict(int)

        all_tokens = set()
        for doc in documents:
            tokens = set(self._tokenize(doc))
            for token in tokens:
                df[token] += 1
                all_tokens.add(token)

        self.vocab = {word: idx for idx, word in enumerate(sorted(all_tokens))}

        for word, _idx in self.vocab.items():
            self.idf[word] = math.log((self.doc_count + 1) / (df[word] + 1)) + 1
        # v6.4.8: df 表留存，供 incremental_fit 延续精确计数
        self._df = dict(df)

    def incremental_fit(self, text: str) -> None:
        """v6.4.8 新增：单文档增量词表扩展。

        修复「fit 后新增文档失索引」：新 token 按当前 doc_count+1 估
        IDF 补进词表；已知 token 的 df 计数 +1（IDF 漂移不回算旧向量，
        见 index_memory 注释）。维度号从当前词表长度起追加，与既有
        向量维度兼容（旧文档在新词上恒为零分量）。
        """
        if not self._df:
            # 未 fit 过（不应发生——调用方保证 fitted），防御性直通
            return
        self.doc_count += 1
        next_idx = len(self.vocab)
        for token in set(self._tokenize(text)):
            if token in self.vocab:
                self._df[token] = self._df.get(token, 0) + 1
                self.idf[token] = math.log(
                    (self.doc_count + 1) / (self._df[token] + 1)) + 1
            else:
                self._df[token] = 1
                self.vocab[token] = next_idx
                next_idx += 1
                self.idf[token] = math.log(
                    (self.doc_count + 1) / 2) + 1

    def _retract_doc(self, text: str) -> None:
        """v6.6.2 (B-2) 新增：按单文档旧文本回退 df/doc_count。

        update 路径（同 doc_id 覆盖写 index_memory）与 remove_memory
        调用：doc_count -1，旧文本全部 token 的 df -1。vocab/idf 词条
        保留不删——删词会移动维度号、作废既有向量；df 归零的 token
        留在词表中，下次 incremental_fit 命中 vocab 分支重新计数。
        """
        if self.doc_count <= 0:
            return
        self.doc_count -= 1
        for token in set(self._tokenize(text)):
            df = self._df.get(token, 0)
            if df <= 0:
                continue
            self._df[token] = df - 1
            if token in self.vocab:
                self.idf[token] = math.log(
                    (self.doc_count + 1) / df) + 1

    def transform(self, text: str) -> Dict[int, float]:
        tokens = self._tokenize(text)
        if not tokens:
            return {}

        tf = Counter(tokens)
        max_tf = max(tf.values())

        vector = {}
        for token, count in tf.items():
            if token in self.vocab:
                idx = self.vocab[token]
                tf_norm = 0.5 + 0.5 * count / max_tf
                vector[idx] = tf_norm * self.idf.get(token, 0)

        norm = math.sqrt(sum(v * v for v in vector.values()))
        if norm > 0:
            vector = {k: v / norm for k, v in vector.items()}

        return vector

    def cosine_similarity(self, v1: Dict[int, float], v2: Dict[int, float]) -> float:
        common = set(v1.keys()) & set(v2.keys())
        dot = sum(v1[k] * v2[k] for k in common)
        return dot


class VectorIndex:
    """向量索引

    v5.6.3 性能修复：向量以稀疏字典存储。TF-IDF 中文 bigram 词表可达上万维，
    旧实现把每篇文档展开成词表长度的稠密 list，单次搜索退化为 O(N*V) 全表
    浮点点积（N=文档数、V=词表大小，二者随语料同时增长），3k 条记忆的混合
    搜索因此达到 ~0.9s。现在：
      - 文档/查询向量一律稀疏化（只保留非零维，单条中文记忆通常仅几十个
        非零 bigram 权重）；
      - 维护维度 -> {doc_id: 权重} 的倒排链 _postings，查询只累计共享非零
        维的候选文档，点积复杂度降到 O(候选数 * 查询非零维)；
      - add/remove 同步维护倒排链，覆盖写入先清旧链。
    为兼容外部直接使用本类，仍接受稠密 list/tuple 输入。
    """

    def __init__(self, dim: int = 384):
        self.dim = dim
        self.vectors: Dict[str, Dict[int, float]] = {}
        self.metadata: Dict[str, Dict] = {}
        self._norms: Dict[str, float] = {}  # 预计算 L2 范数缓存
        self._postings: Dict[int, Dict[str, float]] = {}  # 倒排链
        # v6.4.8: 上次 search 实际遍历的倒排链条目数（性能契约可观测）
        self._last_traversed = 0
        # v6.4.8: 上次 search 是否走了病态回退（全库词查询信号）
        self.last_fallback = False

    @staticmethod
    def _as_sparse(vector) -> Dict[int, float]:
        """稀疏 dict（dict 输入）或稠密 list/tuple 统一转成 {dim: weight}"""
        if isinstance(vector, dict):
            return {int(k): float(v) for k, v in vector.items() if v != 0.0}
        return {i: float(v) for i, v in enumerate(vector) if v != 0.0}

    def _remove_from_postings(self, doc_id: str, sparse: Dict[int, float]):
        for idx in sparse:
            chain = self._postings.get(idx)
            if chain is not None:
                chain.pop(doc_id, None)
                if not chain:
                    del self._postings[idx]

    def add(self, doc_id: str, vector, metadata: Optional[Dict] = None):
        sparse = self._as_sparse(vector)
        if doc_id in self.vectors:
            # 覆盖旧向量：先清理旧倒排链，避免过期权重残留
            self._remove_from_postings(doc_id, self.vectors[doc_id])
        self.vectors[doc_id] = sparse
        if metadata:
            self.metadata[doc_id] = metadata
        self._norms[doc_id] = math.sqrt(sum(v * v for v in sparse.values()))
        for idx, val in sparse.items():
            self._postings.setdefault(idx, {})[doc_id] = val

    def remove(self, doc_id: str):
        sparse = self.vectors.pop(doc_id, None)
        self.metadata.pop(doc_id, None)
        self._norms.pop(doc_id, None)
        if sparse is not None:
            self._remove_from_postings(doc_id, sparse)

    def search(self, query_vector, top_k: int = 10) -> List[Tuple[str, float]]:
        if not self.vectors:
            return []

        q = self._as_sparse(query_vector)
        query_norm = math.sqrt(sum(v * v for v in q.values()))
        if query_norm == 0:
            # v6.4.8: 空查询（无 token/全 vocab miss）≠ 全库词回退。
            # 显式复位 last_fallback，防止继承上一查询的 True 导致
            # query.py 误跳过 fuzzy 拼写兜底（空查询正是 fuzzy 的
            # 设计场景：用户词打错 → 全 miss → fuzzy 纠错召回）。
            self.last_fallback = False
            self._last_traversed = 0
            return [(doc_id, 0.0) for doc_id in list(self.vectors.keys())[:top_k]]

        # v6.4.6 perf: 低区分度查询维剪枝。100k 规模压测发现中文长查询
        # p50 421ms，profile 定位到常见词（如「条目/陈述性/记忆」）的倒排
        # 链全量遍历。两层剪枝：eps 相对阈值 + max_df 停用词。
        # v6.4.8 perf: max_df 从 0.5×N 收紧到 0.05×N。0.5 时半库词链
        # （数十万级遍历）仍进 active，100k 实测 mixed_realistic p50
        # 134ms。常见词的点积贡献近似常数（30k profile 实证 eps 剪不掉
        # 全库词，v6.4.6 注释已论证 top-K 排序不变），链长超库容 5% 的
        # 维一律剪——100k 库下 active 链长上界 5k，遍历毫秒级。
        _EPS_REL = 0.02
        # v6.4.9: 剪枝带低频地板——max(5%×N, 5)。链长 ≤5 是绝对低频
        # 维（噪声地板），任何库容下不剪：3 条级的 e2e 小库若按
        # 0.05×N（=0.15）剪，全部词链被剪光触发 fallback → fuzzy/FTS5
        # 兜底全跳 → adaptive-search 恒空（CI e2e 抓的回归）。100 条
        # 契约库的 10% 链（长 10）仍被正常剪，预算语义不变。
        _max_df_len = max(0.05 * len(self.vectors), 5)
        active = [(idx, qval) for idx, qval in q.items()
                  if qval > _EPS_REL * query_norm
                  and len(self._postings.get(idx, ())) <= _max_df_len]
        self._last_traversed = 0
        # v6.4.8: 全库词回退信号（供 query.py 跳过 fuzzy/FTS5 兜底）
        self.last_fallback = False
        if not active:
            self.last_fallback = True
            # v6.4.8: 回退不再遍历全部倒排链（旧 O(N×dims) 是 100k
            # 全库词查询 209ms 的根因）。全库词点积贡献是常数，top-K
            # 只由相对区分度决定：取最短 _FALLBACK_DIMS 维（区分度最高
            # 的信号），单链截断 _TRAVERSE_CAP 项（平分数下截断不改
            # top-K 语义）。
            _FALLBACK_DIMS = 3
            _TRAVERSE_CAP = 5000
            ranked = sorted(
                q.items(),
                key=lambda kv: len(self._postings.get(kv[0], ())))
            active = ranked[:_FALLBACK_DIMS]
            # islice 免建截断副本（dict(list(x)[:cap]) 的 15k 次 hash
            # 插入在实测里占 ~3ms，30k 病态复现 14→11ms）
            dots: Dict[str, float] = {}
            for idx, qval in active:
                chain = self._postings.get(idx, {})
                pairs = (chain.items() if len(chain) <= _TRAVERSE_CAP
                         else islice(chain.items(), _TRAVERSE_CAP))
                for doc_id, dval in pairs:
                    dots[doc_id] = dots.get(doc_id, 0.0) + qval * dval
                    self._last_traversed += 1
            return self._topk_from_dots(dots, query_norm, top_k)

        # 倒排链累加点积：只访问与查询共享非零维度的候选文档
        # （active 链长上界 _max_df_len，遍历量与库容解耦）
        dots: Dict[str, float] = {}
        for idx, qval in active:
            for doc_id, dval in self._postings.get(idx, {}).items():
                dots[doc_id] = dots.get(doc_id, 0.0) + qval * dval
                self._last_traversed += 1

        # v6.4.6 perf: heapq.nlargest 替代全量 sort——候选集大时
        # O(n·log k) 优于 O(n·log n)，且免建全量列表排序的中间开销。
        return self._topk_from_dots(dots, query_norm, top_k)

    def _topk_from_dots(self, dots: Dict[str, float], query_norm: float,
                        top_k: int) -> List[Tuple[str, float]]:
        """点积累积结果归一化 + top-K 选取（v6.4.8 抽出，回退/正常路径共用）"""
        return heapq.nlargest(
            top_k,
            ((doc_id, dot / (query_norm * self._norms[doc_id]))
             for doc_id, dot in dots.items()
             if self._norms.get(doc_id, 0.0) > 0),
            key=lambda x: x[1])

    def _cosine(self, v1, v2) -> float:
        """保留原始接口（向后兼容），稀疏/稠密输入均支持"""
        s1 = self._as_sparse(v1)
        s2 = self._as_sparse(v2)
        n1 = math.sqrt(sum(a * a for a in s1.values()))
        n2 = math.sqrt(sum(a * a for a in s2.values()))
        if n1 == 0 or n2 == 0:
            return 0.0
        dot = sum(val * s2.get(k, 0.0) for k, val in s1.items())
        return dot / (n1 * n2)


class IndexEngine:
    """索引引擎

    v5.6.5 P1 #5：内存结构（``_doc_texts`` / 稀疏向量 / 倒排链）设置
    LRU 上限，默认 ``DEFAULT_MAX_DOCS`` 条，可由构造参数或环境变量
    ``MINDFORGE_INDEX_MAX_DOCS`` 覆盖（设为 0/负数表示不限制）。超限时
    最久未写入的文档从该进程内加速器淘汰。明文库中这些文档通常仍可由
    SQLite FTS5 与 fuzzy 直接扫持久层补回；但加密库 FTS5 为空，且
    v6.7.6 F19 的水化上限会在 >10 万条时显式告警/暴露截断状态，
    这部分老记忆的召回边界必须按 SECURITY.md 的静态加密边界理解。
    """

    DEFAULT_MAX_DOCS = 100_000

    def __init__(self, db_path: str = "./data/memory.db",
                 max_docs: Optional[int] = None):
        self.db_path = db_path
        # v6.6.2 (B-1)：整把 RLock 串行化内存结构读写（_doc_texts/
        # 稀疏向量/倒排链）。REST 是每请求一线程（ThreadingHTTPServer），
        # search 触发的 _fit_vectorizer 迭代 _doc_texts 与并发
        # index_memory 的插入交错会打出 RuntimeError 并炸穿整次 search
        # （query.py 路 1 无兜底）；add/remove 的多步读改写交错还会向
        # _postings 泄漏幽灵权重。RLock 允许 search→_fit_vectorizer、
        # index_memory→_fit_vectorizer 的同线程重入。
        self._lock = threading.RLock()
        self.vectorizer = TFIDFVectorizer()
        self.vector_index = VectorIndex()
        # v6.4.8: 病态回退信号门面透传（见 search()）
        self.last_fallback = False
        # v6.4.9: FTS5 trigram df 进程内缓存（见 _prune_fts_query）
        self._fts_vocab_cache: Optional[Dict[str, int]] = None
        self._fts_vocab_rowid: int = -1
        self._fts_vocab_cache_ts: float = 0.0
        self._fts_vocab_overflow: bool = False
        self._fitted = False
        self._hydrated = False
        self._doc_texts: Dict[str, str] = {}
        if max_docs is None:
            try:
                max_docs = int(os.environ.get("MINDFORGE_INDEX_MAX_DOCS",
                                             self.DEFAULT_MAX_DOCS))
            except (TypeError, ValueError):
                max_docs = self.DEFAULT_MAX_DOCS
        # None 语义保留：显式 <=0 表示不限制
        self.max_docs = max_docs if max_docs and max_docs > 0 else None
        self.evicted_count = 0

    @property
    def needs_hydration(self) -> bool:
        """是否需要从持久层水合（v5.2.8 新增）

        TF-IDF 向量索引是进程内存结构，CLI 等短生命周期进程启动时为空，
        必须先水合才能搜索到历史记忆。
        """
        return not self._hydrated

    def hydrate(self, documents: Dict[str, str]) -> int:
        """从持久层水合文档（v5.2.8 新增：修复跨进程搜索失效）

        Args:
            documents: {memory_id: content} 映射（通常来自
                StorageEngine.get_indexable_documents()）

        Returns:
            水合的文档数量
        """
        # v6.6.2 (B-1)：与 index/remove/search 共用一把 RLock——
        # hydrate 重建 _doc_texts 与并发 search 的 fit 迭代互斥
        with self._lock:
            if self._hydrated:
                return 0
            self._doc_texts.update(documents)
            self._evict_if_needed()
            # 强制下次搜索时重新 fit，确保词表覆盖保留文档（被淘汰文档仍可经
            # FTS5/fuzzy 召回，见类文档说明）
            self._fitted = False
            self._hydrated = True
            return len(documents)

    def _evict_if_needed(self) -> None:
        """超过内存上限时，按插入顺序（近似 LRU）淘汰最旧文档，
        同步从 _doc_texts、稀疏向量、倒排链三处移除，保证三者一致。"""
        if self.max_docs is None:
            return
        while len(self._doc_texts) > self.max_docs:
            oldest = next(iter(self._doc_texts))
            del self._doc_texts[oldest]
            self.vector_index.remove(oldest)
            self.evicted_count += 1

    def index_memory(self, doc_id: str, text: str, metadata: Optional[Dict] = None):
        """索引记忆"""
        # v6.6.2 (B-1)：内存结构读写全程持锁（RLock 允许下方
        # _fit_vectorizer 同线程重入）
        with self._lock:
            # v6.6.2 (B-2)：同 doc_id 覆盖写（update 路径）先按旧文本
            # 回退 df/doc_count，再经 incremental_fit 重新计入——不再
            # 每次 update 单向 +1 doc_count、df 漂移。未 fit 过时无计数
            # 可回退（随后 _fit_vectorizer 全量重算）。
            old_text = self._doc_texts.get(doc_id)
            if self._fitted and old_text is not None:
                self.vectorizer._retract_doc(old_text)

            self._doc_texts[doc_id] = text

            # v5.6.5 P1 #5: 渐进 fit 触发点（LRU 守卫契约：add 即索引）。
            # v6.4.8 fix: fit 后的增量 add 先 incremental_fit 扩词表再
            # transform——旧逻辑词表锁死在前 5 条文档，此后增量 add 的
            # transform 全 vocab miss（空向量入索引，TF-IDF 路半瘫痪）。
            if not self._fitted and len(self._doc_texts) >= 5:
                self._fit_vectorizer()
            elif self._fitted:
                self.vectorizer.incremental_fit(text)

            if self._fitted:
                vector_dict = self.vectorizer.transform(text)
                self.vector_index.add(doc_id, vector_dict, metadata)

            # v5.6.5 P1 #5: 写入后 LRU 淘汰
            self._evict_if_needed()

    def remove_memory(self, doc_id: str):
        """移除索引"""
        # v6.6.2 (B-1)：与并发 search/fit 互斥
        with self._lock:
            # v6.6.2 (B-2)：同步回退该文档 token 的 df 与 doc_count
            # （此前只清向量，idf 计数只加不减，长期运行单向漂移）
            old_text = self._doc_texts.pop(doc_id, None)
            self.vector_index.remove(doc_id)
            if self._fitted and old_text:
                self.vectorizer._retract_doc(old_text)

    def search(self, query: str, top_k: int = 10) -> List[Tuple[str, float]]:
        """搜索"""
        # v6.6.2 (B-1)：fit 触发与倒排链遍历全程持锁
        with self._lock:
            if not self._fitted and self._doc_texts:
                self._fit_vectorizer()

            if not self._fitted:
                # v6.4.8: 降级路径同样透传病态回退信号（保持门面契约一致）
                self.last_fallback = False
                return self._keyword_search(query, top_k)

            # v5.6.3 性能修复：查询向量同样保持稀疏，走倒排链检索
            query_vec_dict = self.vectorizer.transform(query)
            results = self.vector_index.search(query_vec_dict, top_k)
            # v6.4.8: 把 VectorIndex 的病态回退信号透传到门面层
            # （query.py 据此跳过 fuzzy 兜底路）
            self.last_fallback = self.vector_index.last_fallback
            return results

    def _keyword_search(self, query: str, top_k: int) -> List[Tuple[str, float]]:
        """关键词搜索（降级方案）"""
        query_lower = query.lower()
        scores = []

        for doc_id, text in self._doc_texts.items():
            if not text:
                continue  # v6.1.5 Bug-2 fix: 空文本除零守卫
            text_lower = text.lower()
            score = 0
            for word in query_lower.split():
                if word in text_lower:
                    score += text_lower.count(word)
            if score > 0:
                scores.append((doc_id, score / len(text) * 1000))

        scores.sort(key=lambda x: x[1], reverse=True)
        return scores[:top_k]

    def _fit_vectorizer(self):
        # v6.6.2 (B-1)：长迭代 _doc_texts 全程持锁（调用方已持锁，
        # RLock 同线程重入）
        with self._lock:
            texts = list(self._doc_texts.values())
            self.vectorizer.fit(texts)

            for doc_id, text in self._doc_texts.items():
                vector_dict = self.vectorizer.transform(text)
                self.vector_index.add(doc_id, vector_dict)

            self._fitted = True

    @staticmethod
    def _escape_fts5_query(query: str) -> str:
        """转义 FTS5 查询特殊字符（v5.4.7 新增，v5.7.1 优化多词召回）

        FTS5 MATCH 语法中 + - * ( ) " : 等是特殊字符，
        直接传入会导致 OperationalError。用双引号包裹为短语查询，
        同时转义内部的双引号。

        v5.7.1：按空白分词后用 OR 连接各短语。英文/数字多词查询
        （如 "search bug"）可同时召回含任一短语的文档；中文无空格
        仍为单短语查询，行为不变。
        """
        q = query.strip()
        if not q:
            return q
        tokens = [t for t in q.split() if t]
        # v6.5.12: 停用词剔除——疑问词/虚词只贡献泛化命中
        # v6.5.12: 短语构造前剥离尾标点——"sunrise?" 作为短语在
        # trigram tokenizer 下零匹配（标点不出 gram），AND 整体空
        content_tokens = []
        for t in tokens:
            clean = t.strip('?.!,;:()"')
            if (clean.lower() not in IndexEngine._STOPWORDS
                    and len(clean) > 1):
                content_tokens.append(clean)
        if not content_tokens:
            content_tokens = tokens  # 全是停用词则回退原词（避免空查询）
        # v6.6.1: CJK 长词 gram 兜底——中文问句无空格，整句成单个短语
        # 后在 trigram tokenizer 下要求与语料逐字精确连续匹配；问句措辞
        # 与语料不一致（"用户对什么食物过敏？" vs "我对花生严重过敏"）
        # 时硬零召回且 AND/OR 两阶段兜底均不生效（单短语无 AND）。
        # 改为：含 CJK 且 >=4 字的 token 展开为滑动 3-gram 的 OR 子查询，
        # bm25 以命中的 gram 数量自然排序，语义近似"部分子串匹配"。
        if len(content_tokens) <= 1:
            return IndexEngine._cjk_escaped_or(content_tokens[0])
        # v6.5.12: AND 优先——要求实词共现；调用方 fts_search 在
        # AND 空结果时自动降级 OR（两阶段，见 fts_search）。
        # v6.6.1: 各 token 先经 CJK gram 展开（无 CJK 的 token 保持
        # 短语行为），AND 语义不变。
        escaped = [IndexEngine._cjk_escaped_or(t) for t in content_tokens]
        return " AND ".join(escaped)

    # v6.6.1: CJK 检测与 gram 展开参数
    _CJK_RANGES = (
        (0x4E00, 0x9FFF),   # CJK 统一表意文字
        (0x3400, 0x4DBF),   # 扩展 A
    )
    _CJK_GRAM_MAX = 12          # gram 数上限，约束 OR 查询成本
    # CJK 停用字：gram 全部由这些字构成时无区分度，剔除
    _CJK_STOP_CHARS = frozenset(
        "的了吗呢是在我和与或但就都很个们你他那为什怎么样哪谁时多少"
        "对要会被把给让向往从到于上下出入中里也还又再才只等等吧啊呢"
    )

    @classmethod
    def _cjk_escaped_or(cls, token: str) -> str:
        """含 CJK 且 >=4 字的 token 展开为滑动 3-gram OR 子查询。

        非 CJK 或短 token 保持短语行为（返回带引号的短语查询）。
        展开失败（无有效 gram）时同样回退短语——宁可零匹配也不改变
        既有语义。
        """
        phrase = '"' + token.replace('"', '""') + '"'
        if len(token) < 4:
            return phrase
        if not any(any(lo <= ord(c) <= hi for lo, hi in cls._CJK_RANGES)
                   for c in token):
            return phrase
        all_grams = []
        seen = set()
        for i in range(len(token) - 2):
            g = token[i:i + 3]
            if g in seen:
                continue
            if all(ch in cls._CJK_STOP_CHARS for ch in g):
                continue
            seen.add(g)
            all_grams.append(g)
        # v6.6.2 (B-10.1)：超上限时均匀采样替代顺序截断——顺序截断只
        # 覆盖 token 前段（18 字 token 只留下前 12 个 gram），尾部内容
        # （长问句里常是区分性信息）整段不可搜。均匀采样首尾 gram 必选，
        # 中间按位置等距取点，gram 数上限语义不变。
        if len(all_grams) <= cls._CJK_GRAM_MAX:
            grams = all_grams
        else:
            n = len(all_grams)
            picks = []
            for i in range(cls._CJK_GRAM_MAX):
                pos = i * (n - 1) // (cls._CJK_GRAM_MAX - 1)
                if pos not in picks:
                    picks.append(pos)
            grams = [all_grams[p] for p in picks]
        if not grams:
            return phrase
        return "(" + " OR ".join(
            '"' + g.replace('"', '""') + '"' for g in grams) + ")"

    def _fts_probe_search(self, conn: sqlite3.Connection,
                          escaped: str, top_k: int) -> Optional[List[Tuple[str, float]]]:
        """v6.7.1 P1：FTS5 多词 AND 查询的 probe 单链加速路径。

        瓶颈（40k 库实测）：trigram 短语 AND 查询走 FTS5 M3 计划——
        每个短语拆 3 个 gram 做多链扫描 + 全匹配行 TEMP B-TREE 排序，
        单查询 59.4ms，p50 随库容线性涨（5k:9.9ms → 40k:67.3ms）。

        数学依据：AND 共现行 ⊆ 每个词的命中行集——用 df 上界最小的
        单词做 probe（M1 单链扫描 + rank 排序），LIMIT top_k*20 取
        候选，再在 Python 层验证其余短语的连续子串共现（trigram 短语
        语义 = 连续字符序列，Python `in` 严格等价）。probe 词得分排序
        与 AND 组合 bm25 排序的差异由上层六路融合重打分吸收。

        质量兜底（任一触发即回退原 M3 全链路，召回不劣化）：
        - 任一短语 < 3 字（trigram 查不到短词，probe 结果必空）
        - probe 候选共现过滤后为空（共现行可能在 probe-bm25 截断之外）
        - OR 查询 / 括号子表达式（不适用单链语义）
        - 加密库（memory_fts 无明文内容，共现验证失效——原路径本就
          对加密库返回空，见 add 的 not encrypted 分支）
        Returns None = 回退原路径；List = 加速路径结果。
        """
        if " AND " not in escaped or "(" in escaped:
            return None
        import re as _re
        tokens = _re.findall(r'"([^"]+)"', escaped)
        if len(tokens) < 2:
            return None
        # probe 词选择：df 上界最小（vocab 缓存进程内 O(1) 点查；
        # 缓存未建（首查）时 fallthrough 原路径，避免首查触发全表读）
        if self._fts_vocab_cache is None:
            return None
        total = self._fts_vocab_rowid
        if total <= 0:
            return None
        best_tok, best_ub, ok_tokens = None, None, True
        rest = []
        for tok in tokens:
            if len(tok) < 3:
                ok_tokens = False  # 短词 trigram 无解 → 交原路径
                break
            ub = min(self._fts_vocab_cache.get(tok[i:i + 3], 0)
                     for i in range(len(tok) - 2))
            if best_ub is None or ub < best_ub:
                best_tok, best_ub = tok, ub
            rest.append(tok)
        if not ok_tokens or best_tok is None:
            return None
        if best_ub <= 0:
            return None  # probe 词 df=0 → AND 必空 → 交原路径走 OR 降级
        rest = [t for t in rest if t != best_tok]
        try:
            rows = conn.execute("""
                SELECT m.id, bm25(memory_fts) as score
                FROM memory_fts
                JOIN memories m ON memory_fts.rowid = m.rowid
                WHERE memory_fts MATCH ?
                  AND m.category != 'trash'
                ORDER BY score
                LIMIT ?
            """, ('"' + best_tok.replace('"', '""') + '"', top_k * 20)).fetchall()
            if not rows:
                return None
            # 批量取明文做共现验证（非加密库 content 为明文）
            rowids = [r[0] for r in rows]
            placeholders = ",".join("?" * len(rowids))
            content_rows = conn.execute(
                f"SELECT id, content FROM memories WHERE id IN ({placeholders})",
                rowids).fetchall()
            content_by_id = {r[0]: (r[1] or "") for r in content_rows}
            out = []
            for mid, score in rows:
                c = content_by_id.get(mid)
                if c is None:
                    continue
                if all(tok in c for tok in rest):
                    out.append((mid, score))
                    if len(out) >= top_k:
                        break
            if not out:
                return None
            return out
        except sqlite3.OperationalError:
            return None

    def fts_search(self, conn: sqlite3.Connection, query: str,
                   top_k: int = 10) -> List[Tuple[str, float]]:
        """FTS5 全文搜索（v5.4.7 修复：特殊字符转义）

        v6.4.9: 多词查询先经 _prune_fts_query 剔除高频短语——
        trigram 索引下全库短语的 bm25 评分是 100k 延迟的大头。
        v6.7.1: AND 多词查询走 _fts_probe_search 单链加速路径
        （df 最小词 probe + Python 共现验证，40k 库 p50 59ms→~8ms），
        任何质量兜底条件触发即回退原 M3 全链路，召回不劣化。
        """
        try:
            escaped = self._escape_fts5_query(query)
            if not escaped:
                return []
            escaped = self._prune_fts_query(conn, query, escaped)
            if not escaped:
                return []
            # v6.7.1: 加速路径先行（AND 多词 + vocab 缓存就绪时）
            probe_rows = self._fts_probe_search(conn, escaped, top_k)
            if probe_rows is not None:
                rows = probe_rows
            else:
                # v6.7.1 P1b：子查询先截断再 JOIN（40k 库实测 44.4→33.0ms，
                # -26%）——原形态对全匹配行 JOIN memories 后才 LIMIT，JOIN
                # 放大随库容线性涨；先在内层 LIMIT 再 JOIN，TEMP B-TREE 只
                # 作用于 FTS 行集。trash 过滤留外层（trash 占比≈0，六路融
                # 合候选区不受影响）。
                rows = conn.execute("""
                    SELECT m.id, t.score
                    FROM (SELECT rowid, bm25(memory_fts) as score
                          FROM memory_fts
                          WHERE memory_fts MATCH ?
                          ORDER BY score
                          LIMIT ?) t
                    JOIN memories m ON t.rowid = m.rowid
                    WHERE m.category != 'trash'
                    LIMIT ?
                """, (escaped, top_k, top_k)).fetchall()
            # v6.5.12: AND 两阶段——实词共现空结果时降级 OR（保留
            # 任一词召回兜底）；降级前剔除停用词的 OR 也比旧版干净
            if not rows and " AND " in escaped:
                or_escaped = escaped.replace(" AND ", " OR ")
                rows = conn.execute("""
                    SELECT m.id, bm25(memory_fts) as score
                    FROM memory_fts
                    JOIN memories m ON memory_fts.rowid = m.rowid
                    WHERE memory_fts MATCH ?
                      AND m.category != 'trash'
                    ORDER BY score
                    LIMIT ?
                """, (or_escaped, top_k)).fetchall()
            # v5.5.2 fix: clamp bm25 score to prevent math.exp overflow.
            # bm25 returns negative values (lower = more relevant); a large
            # positive value is anomalous but would cause OverflowError.
            results = []
            for row in rows:
                raw = row[1]
                if raw is None:
                    continue
                clamped = max(-50.0, min(50.0, float(raw)))
                score = 1.0 / (1.0 + math.exp(clamped))
                results.append((row[0], score))
            return results
        except sqlite3.OperationalError:
            return []

    # v6.4.9: 高频短语剪枝比例（与 TF-IDF max_df 0.05 对齐）
    _FTS_MAX_DF_RATIO = 0.05
    # v6.9.27 Y2：fts vocab 进程内缓存 TTL 与条目上限（防长期驻留陈旧 df / 超大词表占内存）
    _FTS_VOCAB_TTL_SECONDS = 60.0
    _FTS_VOCAB_MAX_ENTRIES = 200_000

    # v6.5.12: 检索停用词——疑问词/虚词在对话语料里 df 极高（LoCoMo
    # 300 turn 里 "when"/"did" 各命中 100+ 行），OR 连接下以多词 tf
    # 优势压过低频关键词命中（paint a sunrise 被 "When did Melanie"
    # 泛化命中淹没的实证）。MATCH 构造前剔除。
    _STOPWORDS = frozenset({
        # 英文疑问/助动词/虚词
        "when", "where", "what", "who", "whom", "whose", "why", "how",
        "did", "does", "do", "is", "was", "were", "are", "be", "been",
        "the", "a", "an", "of", "to", "in", "on", "at", "for", "with",
        "and", "or", "but", "if", "that", "this", "these", "those",
        "it", "its", "as", "by", "from", "has", "have", "had",
        "will", "would", "can", "could", "should", "shall",
        "i", "you", "he", "she", "we", "they", "me", "him", "her",
        "us", "them", "my", "your", "his", "their", "our",
        "not", "no", "yes", "so", "up", "out", "about", "into",
        "over", "after", "again", "then", "once", "here", "there",
        "all", "any", "both", "each", "few", "more", "most", "other",
        "some", "such", "only", "own", "same", "than", "too", "very",
        # 中文虚词/疑问
        "的", "了", "吗", "呢", "是", "在", "我", "你", "他", "她",
        "它", "们", "和", "与", "或", "但", "就", "都", "很",
        "什么", "怎么", "怎样", "哪里", "哪个", "谁", "为什么",
        "时候", "多少",
    })

    def invalidate_fts_vocab_cache(self) -> None:
        """v6.6.2 (B-3)：FTS df 剪枝缓存手动失活钩子。

        _prune_fts_query 的 df 缓存以 memories.max(rowid) 为失效标记，
        只能感知 INSERT/删尾行——UPDATE 改内容不改 rowid，缓存 df 停在
        旧值：词被内容移除时 df 偏大被误剪（目标文档从 FTS 路整条丢失），
        新增高频词时 df 偏小不剪（bm25 泛化洪水回归）。内容 UPDATE 后由
        写路径（mindforge.update_memory）调用本方法强制下次重载 vocab。
        rebuild_fts 后同理适用。
        """
        self._fts_vocab_cache = None
        self._fts_vocab_rowid = -1
        self._fts_vocab_cache_ts = 0.0
        self._fts_vocab_overflow = False

    def _prune_fts_query(self, conn: sqlite3.Connection, query: str,
                         escaped: str) -> str:
        """剔除 MATCH 里必然无区分度的高频短语。

        短语 df 上界 = min(该词全部 trigram 的 df)（短语匹配行 ⊆
        每个 trigram 行集的交集）。上界超库容 5% 的词剔除；全被剔除
        时留上界最小的那个，防空 MATCH。
        df 来自 fts5vocab 的进程内缓存（首查全表读一次，此后 O(1)
        点查；以 memories.max_rowid 为失效标记，覆盖 add/update；
        硬删导致的 df 缓存偏大只会让剪枝偏保守，5% 阈值级近似）。
        """
        # v6.6.1: 括号子表达式（CJK gram OR 展开）不支持短语级重组——
        # 重组会把 OR 子查询内的 gram 错误地用 AND 连接，直接跳过剪枝
        if "(" in escaped:
            return escaped
        # v6.5.12: 从 escaped 解析短语（而非原始 query）——AND 语义下
        # escaped 只含实词，prune 的 df 判断与重组都应基于同一词集
        import re as _re2
        tokens = _re2.findall(r'"([^"]+)"', escaped) or [
            t for t in query.split() if t]
        if len(tokens) <= 1:
            return escaped
        try:
            row = conn.execute(
                "SELECT max(rowid) FROM memories").fetchone()
            total = (row[0] or 0) if row else 0
            if total < 200:
                return escaped  # 小库 df 语义不稳
            now_mono = time.monotonic()
            expired = (now_mono - self._fts_vocab_cache_ts) > self._FTS_VOCAB_TTL_SECONDS
            if (self._fts_vocab_cache is None
                    or total != self._fts_vocab_rowid or expired):
                # v6.9.27 Y2：读路径禁止 DDL——memory_fts_v 虚表由 StorageEngine
                # 初始化/迁移阶段统一创建；此处只读 SELECT，带 TTL 与条目上限，
                # 超出上限时对未命中词回退点查，绝不因截断缓存误判 df=0。
                vocab: Dict[str, int] = {}
                overflow = False
                cur = None
                try:
                    cur = conn.execute("SELECT term, doc FROM memory_fts_v")
                    for term, doc in cur:
                        vocab[term] = int(doc or 0)
                        if len(vocab) >= self._FTS_VOCAB_MAX_ENTRIES:
                            overflow = True
                            break
                except sqlite3.OperationalError:
                    # 外部独立连接未建 memory_fts_v 虚表（如纯 sqlite 测试连接）：
                    # 读路径同样绝不执行 DDL，改为用 memory_fts 的 trigram MATCH
                    # 按需统计本查询涉及的少量 trigram df（仅点查缓存，不扫全表）。
                    needed = sorted({t[i:i + 3] for t in tokens if len(t) >= 3
                                     for i in range(len(t) - 2)})
                    for tg in needed:
                        r = conn.execute(
                            "SELECT COUNT(*) FROM memory_fts WHERE memory_fts MATCH ?",
                            ('"' + tg.replace('"', '""') + '"',)).fetchone()
                        vocab[tg] = int(r[0]) if r else 0
                finally:
                    if cur is not None:
                        cur.close()
                self._fts_vocab_cache = vocab
                self._fts_vocab_rowid = total
                self._fts_vocab_cache_ts = now_mono
                self._fts_vocab_overflow = overflow
            df_map = self._fts_vocab_cache

            def _term_df(term: str) -> int:
                if term in df_map:
                    return df_map[term]
                if self._fts_vocab_overflow:
                    r = conn.execute(
                        "SELECT doc FROM memory_fts_v WHERE term = ?",
                        (term,)).fetchone()
                    return int(r[0]) if r else 0
                return 0

            budget = self._FTS_MAX_DF_RATIO * total
            kept = []
            best, best_ub = None, None
            for tok in tokens:
                if len(tok) < 3:
                    ub = 0  # trigram 查不了短词，保留
                else:
                    ub = min(_term_df(tok[i:i + 3])
                             for i in range(len(tok) - 2))
                if ub <= budget:
                    kept.append(tok)
                if best_ub is None or ub < best_ub:
                    best, best_ub = tok, ub
            # v6.5.12: 重组保持输入连接词——AND 两阶段语义不能被
            # prune 降级成 OR（否则泛化洪水回归）
            joiner = " AND " if " AND " in escaped else " OR "
            if not kept:
                kept = [best] if best else []
                return joiner.join(
                    '"' + t.replace('"', '""') + '"' for t in kept)
            if len(kept) == len(tokens):
                return escaped
            return joiner.join(
                '"' + t.replace('"', '""') + '"' for t in kept)
        except sqlite3.Error:
            return escaped
