"""
MindForge 嵌入引擎

多后端适配器架构（v5.4.6 新增）：
- sentence-transformers（本地 CPU 推理，默认）
- OpenAI Embedding API（需 API key，无 GPU 友好）
- Ollama（本地推理服务）
- 自定义 HTTP 端点

通过环境变量或构造参数配置后端：
  MINDFORGE_EMBEDDING_BACKEND=sentence_transformers|openai|ollama|http|fastembed
  OPENAI_API_KEY=sk-...
  MINDFORGE_EMBEDDING_MODEL=text-embedding-3-small
  MINDFORGE_EMBEDDING_API_URL=https://custom.endpoint/embed
  OLLAMA_HOST=http://localhost:11434
  MINDFORGE_EMBEDDING_BACKEND=fastembed  # v6.5.0：本地 ONNX 轻量后端（零 torch 依赖）
  HF_ENDPOINT=https://hf-mirror.com      # v6.5.0：HF 模型下载镜像（网络受限环境）
  MINDFORGE_EMBEDDING_BACKEND=fake        # v5.7.8：确定性伪向量（测试/评测基线，无需模型）


默认模型: paraphrase-multilingual-MiniLM-L12-v2 (384 维, ~120MB, 支持50+语言)
"""

import struct
import logging
import os
import sys
import threading
import json
from typing import List, Optional, Tuple
from abc import ABC, abstractmethod

logger = logging.getLogger(__name__)


def _require_http_url(url: str) -> str:
    """只接受 http(s) 端点且不允许内嵌登录凭据（userinfo）。"""
    from urllib.parse import urlparse
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"嵌入端点必须以 http:// 或 https:// 开头：{url!r}")
    parsed = urlparse(url)
    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError(f"嵌入端点不允许包含 userinfo 或缺少主机名：{url!r}")
    return url


#: OpenAI / Ollama 嵌入响应体上限（与 HTTPBackend 默认 16 MiB 对齐，防内存放大）
_EMBED_MAX_RESPONSE_BYTES = 16 * 1024 * 1024


def _read_embedding_limited(resp) -> bytes:
    from .module_defaults import get_connectors_module
    return get_connectors_module()._read_limited(
        resp, max_bytes=_EMBED_MAX_RESPONSE_BYTES)


# 默认模型名
DEFAULT_MODEL = "paraphrase-multilingual-MiniLM-L12-v2"

# 默认维度（all-MiniLM-L6-v2 输出 384 维）
DEFAULT_DIMENSION = 384


# ===== 后端适配器抽象基类 =====

class EmbeddingBackend(ABC):
    """嵌入后端抽象基类

    所有后端适配器需实现 encode / encode_batch / is_available / dimension / model_name。
    """

    @property
    @abstractmethod
    def is_available(self) -> bool:
        """后端是否可用"""
        ...

    @property
    @abstractmethod
    def dimension(self) -> int:
        """嵌入向量维度"""
        ...

    @property
    @abstractmethod
    def model_name(self) -> str:
        """模型名称"""
        ...

    @abstractmethod
    def encode(self, text: str) -> Optional[List[float]]:
        """编码单条文本"""
        ...

    @abstractmethod
    def encode_batch(self, texts: List[str]) -> Optional[List[List[float]]]:
        """批量编码文本"""
        ...


# ===== sentence-transformers 后端（默认） =====

class SentenceTransformerBackend(EmbeddingBackend):
    """sentence-transformers 本地推理后端

    可选依赖，未安装时 is_available 返回 False。
    """

    def __init__(self, model_name: str = DEFAULT_MODEL):
        self._model_name = model_name
        self._model = None
        self._dimension = DEFAULT_DIMENSION
        self._load_attempted = False
        self._available = False

    @property
    def is_available(self) -> bool:
        if not self._load_attempted:
            self._try_load()
        return self._available

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_name(self) -> str:
        return self._model_name

    def _try_load(self):
        self._load_attempted = True
        try:
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(self._model_name)
            test_vec = self._model.encode("test", show_progress_bar=False)
            self._dimension = len(test_vec)
            self._available = True
            logger.info("SentenceTransformerBackend 加载成功: %s (dim=%d)",
                        self._model_name, self._dimension)
        except ImportError:
            logger.warning(
                "sentence-transformers 未安装，向量检索不可用。"
                "安装: pip install sentence-transformers")
            self._available = False
        except Exception as e:
            logger.warning("SentenceTransformerBackend 加载失败: %s", e)
            self._available = False

    def encode(self, text: str) -> Optional[List[float]]:
        if not self.is_available or not text:
            return None
        try:
            vec = self._model.encode(text, show_progress_bar=False,
                                     normalize_embeddings=True)
            return vec.tolist()
        except Exception as e:
            logger.warning("encode 失败: %s", e)
            return None

    def encode_batch(self, texts: List[str]) -> Optional[List[List[float]]]:
        if not self.is_available or not texts:
            return None
        try:
            vecs = self._model.encode(
                texts, show_progress_bar=False,
                normalize_embeddings=True, batch_size=32)
            return [v.tolist() for v in vecs]
        except Exception as e:
            logger.warning("encode_batch 失败: %s", e)
            return None


# ===== OpenAI Embedding 后端 =====

class OpenAIBackend(EmbeddingBackend):
    """OpenAI Embedding API 后端

    需要设置 OPENAI_API_KEY 环境变量。
    可通过 MINDFORGE_EMBEDDING_MODEL 指定模型（默认 text-embedding-3-small）。
    """

    def __init__(self, model_name: str = "text-embedding-3-small",
                 api_key: str = "", api_base: str = ""):
        self._model_name = model_name
        self._api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self._api_base = api_base or os.environ.get("OPENAI_API_BASE",
                                                     "https://api.openai.com/v1")
        self._dimension = 1536  # text-embedding-3-small 默认 1536 维
        self._available = False
        self._load_attempted = False

    @property
    def is_available(self) -> bool:
        if not self._load_attempted:
            self._try_load()
        return self._available

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_name(self) -> str:
        return self._model_name

    def _try_load(self):
        self._load_attempted = True
        if not self._api_key:
            logger.warning("OpenAIBackend: OPENAI_API_KEY 未设置")
            self._available = False
            return
        try:
            pass
            # 探测维度：发送一条测试请求
            result = self._call_api(["test"])
            if result and len(result) > 0:
                self._dimension = len(result[0])
                self._available = True
                logger.info("OpenAIBackend 加载成功: %s (dim=%d)",
                            self._model_name, self._dimension)
            else:
                self._available = False
        except Exception as e:
            logger.warning("OpenAIBackend 加载失败: %s", e)
            self._available = False

    def _call_api(self, texts: List[str]) -> Optional[List[List[float]]]:
        """调用 OpenAI Embeddings API"""
        if not self._api_key:
            return None
        try:
            import urllib.request
            import urllib.error

            url = _require_http_url(f"{self._api_base}/embeddings")
            payload = json.dumps({
                "model": self._model_name,
                "input": texts,
            }).encode("utf-8")

            req = urllib.request.Request(
                url,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            if self._api_key:
                req.add_unredirected_header("Authorization", f"Bearer {self._api_key}")
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(_read_embedding_limited(resp).decode("utf-8"))
            embeddings = [item["embedding"] for item in data["data"]]
            return embeddings
        except urllib.error.HTTPError as e:
            logger.warning("OpenAI API HTTP 错误: %d %s", e.code, e.reason)
            return None
        except Exception as e:
            logger.warning("OpenAI API 调用失败: %s", e)
            return None

    def encode(self, text: str) -> Optional[List[float]]:
        if not self.is_available or not text:
            return None
        result = self._call_api([text])
        if result and len(result) > 0:
            return result[0]
        return None

    def encode_batch(self, texts: List[str]) -> Optional[List[List[float]]]:
        if not self.is_available or not texts:
            return None
        # OpenAI API 单次最多 2048 条
        all_results = []
        batch_size = 100
        for i in range(0, len(texts), batch_size):
            batch = texts[i:i + batch_size]
            result = self._call_api(batch)
            if result:
                all_results.extend(result)
            else:
                return None
        return all_results


# ===== Ollama 后端 =====

class OllamaBackend(EmbeddingBackend):
    """Ollama 本地嵌入后端

    需要本地运行 Ollama 服务。通过 OLLAMA_HOST 配置地址（默认 http://localhost:11434）。
    通过 MINDFORGE_EMBEDDING_MODEL 指定模型（默认 nomic-embed-text）。
    """

    def __init__(self, model_name: str = "nomic-embed-text",
                 host: str = ""):
        self._model_name = model_name
        self._host = host or os.environ.get("OLLAMA_HOST",
                                            "http://localhost:11434")
        self._dimension = 768  # nomic-embed-text 默认 768 维
        self._available = False
        self._load_attempted = False

    @property
    def is_available(self) -> bool:
        if not self._load_attempted:
            self._try_load()
        return self._available

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_name(self) -> str:
        return self._model_name

    def _try_load(self):
        self._load_attempted = True
        try:
            result = self._call_api("test")
            if result:
                self._dimension = len(result)
                self._available = True
                logger.info("OllamaBackend 加载成功: %s (dim=%d)",
                            self._model_name, self._dimension)
            else:
                self._available = False
        except Exception as e:
            logger.warning("OllamaBackend 加载失败: %s", e)
            self._available = False

    def _call_api(self, text: str) -> Optional[List[float]]:
        """调用 Ollama Embeddings API"""
        try:
            import urllib.request
            import urllib.error

            url = _require_http_url(f"{self._host}/api/embeddings")
            payload = json.dumps({
                "model": self._model_name,
                "prompt": text,
            }).encode("utf-8")

            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(_read_embedding_limited(resp).decode("utf-8"))
            return data.get("embedding")
        except urllib.error.URLError as e:
            logger.warning("Ollama 连接失败（服务未启动？）: %s", e)
            return None
        except Exception as e:
            logger.warning("Ollama API 调用失败: %s", e)
            return None

    def encode(self, text: str) -> Optional[List[float]]:
        if not self.is_available or not text:
            return None
        return self._call_api(text)

    def encode_batch(self, texts: List[str]) -> Optional[List[List[float]]]:
        """批量编码文本为向量。

        v5.4.8 P2-001 修复：
        - 小批量（<4）使用串行，避免线程池开销
        - 部分失败时返回部分结果而不是整体失败
        """
        if not self.is_available or not texts:
            return None

        n = len(texts)

        # 小批量：串行处理，避免线程池开销
        if n < 4:
            results = []
            for text in texts:
                vec = self._call_api(text)
                if vec is not None:
                    results.append(vec)
            return results if results else None

        # 大批量：并发处理
        from concurrent.futures import ThreadPoolExecutor, as_completed
        results = [None] * n
        failed_count = 0

        with ThreadPoolExecutor(max_workers=min(8, n)) as executor:
            future_to_idx = {
                executor.submit(self._call_api, text): i
                for i, text in enumerate(texts)
            }
            for future in as_completed(future_to_idx):
                idx = future_to_idx[future]
                try:
                    vec = future.result()
                    if vec is not None:
                        results[idx] = vec
                    else:
                        failed_count += 1
                except Exception:
                    failed_count += 1

        # 全部失败
        if failed_count == n:
            return None

        # 部分失败：记录警告但返回成功部分
        if failed_count > 0:
            logger.warning(
                "Ollama batch: %d/%d succeeded, %d failed",
                n - failed_count, n, failed_count
            )

        # 过滤掉 None
        return [r for r in results if r is not None]


# ===== 自定义 HTTP 后端 =====

class HTTPBackend(EmbeddingBackend):
    """自定义 HTTP 嵌入后端

    通过 MINDFORGE_EMBEDDING_API_URL 指定端点 URL。
    端点需接受 POST {"texts": ["..."]} 并返回 {"embeddings": [[...]]}。
    可选设置 MINDFORGE_EMBEDDING_API_KEY 用于 Bearer 认证。

    .. warning::
        **远程 HTTP embedding 会把明文记忆内容发送到该端点**——调用本后端
        等同于把原文交给远端推理服务（端到端加密库也会在推理时解密后外发）。
        请仅指向你信任的 HTTPS 端点或本机回环服务，切勿用不可信公网明文端点。

    SSRF 防护（v6.9.27 O14）：
    - 默认放行本机回环（localhost / 127.0.0.1 / ::1），方便本地 TEI/vLLM；
    - 私网/CGNAT 地址默认拦截，设置 ``MINDFORGE_HTTP_EMBEDDING_ALLOW_PRIVATE=1``
      或构造参数 ``allow_private=True`` 可放行；
    - 云元数据（169.254.169.254 等）与链路本地/未指定地址**始终拦截**，
      不因私网放行开关而放开；URL 不允许携带 userinfo；
    - 响应体流式限量读取（默认 16MB，``max_response_bytes`` 可覆盖），
      超限即中止读取，防内存放大。
    """

    def __init__(self, api_url: str = "", api_key: str = "",
                 model_name: str = "custom", dimension: int = 0,
                 allow_private: bool = False, allow_loopback: bool = True,
                 max_response_bytes: int = 16 * 1024 * 1024):
        self._model_name = model_name
        self._api_url = api_url or os.environ.get("MINDFORGE_EMBEDDING_API_URL", "")
        self._api_key = api_key or os.environ.get("MINDFORGE_EMBEDDING_API_KEY", "")
        self._dimension = dimension or int(os.environ.get("MINDFORGE_EMBEDDING_DIM", "0"))
        self._allow_private = bool(allow_private)
        self._allow_loopback = bool(allow_loopback)
        self._max_response_bytes = int(max_response_bytes)
        self._available = False
        self._load_attempted = False

    def _validate_endpoint(self, url: str) -> None:
        """校验 http(s) URL 及目标 IP 是否属于允许范围（SSRF 防护）。"""
        import ipaddress
        import socket
        import urllib.parse
        from .module_defaults import get_connectors_module
        _conn = get_connectors_module()

        _require_http_url(url)
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname or ""
        if not host or parsed.username is not None:
            raise ValueError(f"嵌入端点 URL 必须含合法主机名且不得含登录凭据: {url!r}")

        allow_private = self._allow_private or (
            os.environ.get("MINDFORGE_HTTP_EMBEDDING_ALLOW_PRIVATE", "")
            .strip().lower() in ("1", "true", "yes", "on"))

        # 优先复用 connectors 的公网 IP 解析器（全 A/AAAA 记录公网校验 + 防 CGNAT 等）
        if not self._allow_loopback and not allow_private:
            if _conn._resolve_safe_ip(host) is not None:
                return

        try:
            infos = socket.getaddrinfo(host, None)
        except Exception as exc:
            raise ValueError(f"嵌入端点主机解析失败: {host} ({exc})") from exc
        if not infos:
            raise ValueError(f"嵌入端点主机解析无结果: {host}")

        cgnat = ipaddress.ip_network("100.64.0.0/10")
        metadata_ips = {
            ipaddress.ip_address("169.254.169.254"),  # AWS/GCP/OpenStack IMDS
            ipaddress.ip_address("169.254.170.2"),    # ECS task metadata
            ipaddress.ip_address("100.100.100.200"),  # Alibaba Cloud metadata
        }
        for info in infos:
            try:
                ip = ipaddress.ip_address(info[4][0])
            except ValueError as exc:
                raise ValueError(f"嵌入端点解析到非法 IP: {info[4][0]!r}") from exc
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            # 云元数据与链路本地/未指定地址：硬拦截（即使 allow_private=1 也不放行）
            if ip in metadata_ips or ip.is_link_local or ip.is_unspecified:
                raise ValueError(
                    f"嵌入端点禁止指向云元数据/链路本地危险地址: {ip}（SSRF 防护）")
            if ip.is_multicast or ip.is_reserved:
                raise ValueError(f"嵌入端点禁止指向组播/保留地址: {ip}（SSRF 防护）")
            if ip.is_loopback:
                if not self._allow_loopback:
                    raise ValueError(f"嵌入端点未允许回环地址: {ip}")
                continue
            if ip.is_private or ip in cgnat:
                if not allow_private:
                    raise ValueError(
                        f"嵌入端点禁止指向内网地址: {ip}（如需内网推理服务，请设置 "
                        "MINDFORGE_HTTP_EMBEDDING_ALLOW_PRIVATE=1）")
                continue

    @property
    def is_available(self) -> bool:
        if not self._load_attempted:
            self._try_load()
        return self._available

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_name(self) -> str:
        return self._model_name

    def _try_load(self):
        self._load_attempted = True
        if not self._api_url:
            logger.warning("HTTPBackend: MINDFORGE_EMBEDDING_API_URL 未设置")
            self._available = False
            return
        try:
            result = self._call_api(["test"])
            if result and len(result) > 0:
                if self._dimension == 0:
                    self._dimension = len(result[0])
                self._available = True
                logger.info("HTTPBackend 加载成功: %s (dim=%d)",
                            self._api_url, self._dimension)
            else:
                self._available = False
        except Exception as e:
            logger.warning("HTTPBackend 加载失败: %s", e)
            self._available = False

    def _call_api(self, texts: List[str]) -> Optional[List[List[float]]]:
        try:
            import urllib.request
            import urllib.error
            from .module_defaults import get_connectors_module
            _conn = get_connectors_module()

            url = _require_http_url(self._api_url)
            self._validate_endpoint(url)

            payload = json.dumps({"texts": texts}).encode("utf-8")
            headers = {"Content-Type": "application/json"}

            req = urllib.request.Request(
                url,
                data=payload,
                headers=headers,
                method="POST",
            )
            if self._api_key:
                # unredirected_header：跨域重定向时 urllib 不会携带 Authorization
                req.add_unredirected_header("Authorization", f"Bearer {self._api_key}")
            # 保持 urlopen 入口（兼容代理环境与调用方对 urlopen 的 mock/拦截），
            # 在打开前与跟随重定向后各做一次 SSRF 主机复核，并用 _read_limited
            # 流式限量读取响应体（替代无上限 resp.read()）。
            with urllib.request.urlopen(req, timeout=30) as resp:
                final_url = getattr(resp, "geturl", lambda: url)() or url
                if final_url != url:
                    self._validate_endpoint(final_url)
                raw = _conn._read_limited(resp, max_bytes=self._max_response_bytes)
                data = json.loads(raw.decode("utf-8"))
            if isinstance(data, list):
                return data
            return data.get("embeddings") or data.get("data")
        except Exception as e:
            logger.warning("HTTP Backend 调用失败: %s", e)
            return None

    def encode(self, text: str) -> Optional[List[float]]:
        if not self.is_available or not text:
            return None
        result = self._call_api([text])
        if result and len(result) > 0:
            return result[0]
        return None

    def encode_batch(self, texts: List[str], batch_size: int = 100) -> Optional[List[List[float]]]:
        """批量编码文本为向量。

        v5.4.8 P1-002 修复：添加 batch_size 限制，分批发送请求，
        防止大量文本导致 413 错误或超时。
        """
        if not self.is_available or not texts:
            return None

        # 分批处理
        all_results = []
        for i in range(0, len(texts), batch_size):
            chunk = texts[i:i + batch_size]
            result = self._call_api(chunk)
            if result is None:
                logger.warning("HTTPBackend batch %d-%d failed", i, i + len(chunk))
                return None
            all_results.extend(result)
        return all_results


# ===== fastembed 本地 ONNX 后端（v6.5.0） =====

class FastEmbedBackend(EmbeddingBackend):
    """fastembed 本地 ONNX 推理后端（v6.5.0 新增）

    零 torch 依赖：onnxruntime CPU 推理，适合无 GPU / pip 大件受限环境。
    首次使用时从 HuggingFace 下载 ONNX 模型（~33MB），后续完全离线。

    与 sentence_transformers 后端的差异：
    - 依赖链轻：fastembed + onnxruntime + tokenizers（无 torch/numpy 大件）
    - CPU 推理延迟低（单句毫秒级），适合级联检索的本地向量路
    - 查询向量带 LRU 缓存（重复查询零推理成本）

    模型下载网络受限时，设置 HF 镜像：
      export HF_ENDPOINT=https://hf-mirror.com
    （须在进程启动前设置；后端加载时也会尝试 setdefault 补救）

    环境变量：
      MINDFORGE_EMBEDDING_BACKEND=fastembed
      MINDFORGE_EMBEDDING_MODEL=BAAI/bge-small-en-v1.5   # 默认
    """

    DEFAULT_FASTEMBED_MODEL = "BAAI/bge-small-en-v1.5"
    # 查询向量 LRU 缓存容量（评测/线上重复查询命中率可观）
    _QUERY_CACHE_SIZE = 1024

    def __init__(self, model_name: str = ""):
        self._model_name = model_name or self.DEFAULT_FASTEMBED_MODEL
        self._model = None
        self._dimension = DEFAULT_DIMENSION  # bge-small 同为 384 维
        self._load_attempted = False
        self._available = False
        # LRU 查询缓存：text -> vec（手写 OrderedDict LRU，避免可变返回值被污染）
        from collections import OrderedDict
        self._query_cache: "OrderedDict[str, List[float]]" = OrderedDict()

    @property
    def is_available(self) -> bool:
        if not self._load_attempted:
            self._try_load()
        return self._available

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_name(self) -> str:
        return self._model_name

    def _try_load(self):
        self._load_attempted = True
        try:
            # 网络受限环境：HF 镜像补救（若 huggingface_hub 未导入则生效）
            os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
            from fastembed import TextEmbedding
            self._model = TextEmbedding(model_name=self._model_name)
            test_vec = next(iter(self._model.embed(["test"])))
            self._dimension = len(test_vec.tolist())
            self._available = True
            logger.info("FastEmbedBackend 加载成功: %s (dim=%d)",
                        self._model_name, self._dimension)
        except ImportError:
            logger.warning(
                "fastembed 未安装，向量检索不可用。"
                "安装: pip install fastembed")
            self._available = False
        except Exception as e:
            logger.warning("FastEmbedBackend 加载失败: %s", e)
            self._available = False

    def encode(self, text: str) -> Optional[List[float]]:
        if not self.is_available or not text:
            return None
        # LRU 命中：直接返回缓存副本
        cached = self._query_cache.get(text)
        if cached is not None:
            self._query_cache.move_to_end(text)
            return list(cached)
        try:
            vec = next(iter(self._model.embed([text]))).tolist()
            self._cache_put(text, vec)
            return vec
        except Exception as e:
            logger.warning("FastEmbedBackend encode 失败: %s", e)
            return None

    def encode_batch(self, texts: List[str]) -> Optional[List[List[float]]]:
        if not self.is_available or not texts:
            return None
        try:
            results = [v.tolist() for v in self._model.embed(texts)]
            for t, v in zip(texts, results, strict=True):
                self._cache_put(t, v)
            return results
        except Exception as e:
            logger.warning("FastEmbedBackend encode_batch 失败: %s", e)
            return None

    def _cache_put(self, text: str, vec: List[float]):
        """写入 LRU 缓存并淘汰最旧条目"""
        self._query_cache[text] = list(vec)
        self._query_cache.move_to_end(text)
        while len(self._query_cache) > self._QUERY_CACHE_SIZE:
            self._query_cache.popitem(last=False)


# ===== 确定性伪向量后端（v5.7.8） =====

class FakeBackend(EmbeddingBackend):
    """确定性伪向量后端（v5.7.8 新增）

    不依赖任何模型 / 网络，为测试与评测基线提供确定性向量：
    - 相同文本 → 相同向量（可复现）
    - 共享字符 bigram 的文本 → 余弦相似度更高（近似词面重合）
    - 输出 L2 归一化

    用途：
    - CI / 无模型环境跑通向量检索完整链路
    - benchmarks/embedding_eval.py 提供可复现基线
      （MINDFORGE_EMBEDDING_BACKEND=fake 或 create_backend("fake")）
    - 开发者本地快速冒烟

    注意：伪向量不代表真实语义，仅在无真实模型时作链路与基线用途。
    """

    def __init__(self, model_name: str = "fake-bigram", seed: int = 42,
                 dimension: int = 384):
        self._model_name = model_name
        self._seed = int(seed)
        self._dimension = int(dimension)
        self._available = True

    @property
    def is_available(self) -> bool:
        return True

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_name(self) -> str:
        return self._model_name

    def _vec(self, text: str) -> List[float]:
        import hashlib
        n = self._dimension
        vec = [0.0] * n
        t = text.lower()
        seed_b = self._seed.to_bytes(4, "big")
        # 字符 bigram 哈希桶（位置无关 → 词面重合度高者相似）
        for i in range(len(t) - 1):
            g = t[i:i + 2]
            if g == "  " or g[0] == " " or g[1] == " ":
                continue
            h = hashlib.blake2b(
                g.encode("utf-8", "ignore") + seed_b, digest_size=8).digest()
            v = int.from_bytes(h, "big") / 2 ** 64
            idx = int.from_bytes(
                hashlib.blake2b(g.encode("utf-8", "ignore") + b"\x01" + seed_b,
                                digest_size=4).digest(), "big") % n
            vec[idx] += v
        # 单字符（权重减半）
        for ch in set(t):
            if ch.isspace():
                continue
            h = hashlib.blake2b(
                ch.encode("utf-8", "ignore") + seed_b, digest_size=8).digest()
            v = int.from_bytes(h, "big") / 2 ** 64
            idx = int.from_bytes(
                hashlib.blake2b(ch.encode("utf-8", "ignore") + b"\x02" + seed_b,
                                digest_size=4).digest(), "big") % n
            vec[idx] += v * 0.5
        norm = sum(x * x for x in vec) ** 0.5
        if norm > 0:
            vec = [x / norm for x in vec]
        return vec

    def encode(self, text: str) -> Optional[List[float]]:
        if not text:
            return None
        return self._vec(text)

    def encode_batch(self, texts: List[str]) -> Optional[List[List[float]]]:
        if not texts:
            return None
        return [self._vec(t) for t in texts]


class NoneBackend(EmbeddingBackend):
    """显式禁用向量嵌入的后端（v6.9.27 O9）。

    注册名 ``"none"``，供零依赖/Dockerfile 最小镜像等无向量场景显式配置：
    ``is_available`` 恒为 ``False``，``encode`` / ``encode_batch`` 恒返回
    ``None``，不尝试 import 模型库、不抛错、不刷告警日志。
    """

    def __init__(self, model_name: str = "none", dimension: int = DEFAULT_DIMENSION):
        self._model_name = model_name or "none"
        self._dimension = int(dimension or DEFAULT_DIMENSION)

    @property
    def is_available(self) -> bool:
        return False

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_name(self) -> str:
        return self._model_name

    def encode(self, text: str) -> Optional[List[float]]:
        return None

    def encode_batch(self, texts: List[str]) -> Optional[List[List[float]]]:
        return None


# ===== 后端工厂 =====

_BACKEND_REGISTRY = {
    "sentence_transformers": SentenceTransformerBackend,
    "openai": OpenAIBackend,
    "ollama": OllamaBackend,
    "http": HTTPBackend,
    "fastembed": FastEmbedBackend,  # v6.5.0：本地 ONNX 轻量后端
    "fake": FakeBackend,  # v5.7.8：确定性测试/评测后端
    "none": NoneBackend,  # v6.9.27：显式关闭向量嵌入（零依赖降级）
}


def create_backend(backend_name: str = "", model_name: str = "",
                   **kwargs) -> EmbeddingBackend:
    """创建嵌入后端实例

    Args:
        backend_name: 后端名称，空则从环境变量 MINDFORGE_EMBEDDING_BACKEND 读取，
                      默认 sentence_transformers
        model_name: 模型名称，空则从环境变量读取
        **kwargs: 传递给后端构造函数的额外参数

    Returns:
        EmbeddingBackend 实例
    """
    backend_name = backend_name or os.environ.get(
        "MINDFORGE_EMBEDDING_BACKEND", "sentence_transformers")
    model_name = model_name or os.environ.get("MINDFORGE_EMBEDDING_MODEL", "")

    cls = _BACKEND_REGISTRY.get(backend_name)
    if cls is None:
        raise ValueError(
            f"未知嵌入后端: {backend_name!r}。"
            f"支持: {', '.join(sorted(_BACKEND_REGISTRY))}"
        )

    if backend_name == "openai":
        model = model_name or "text-embedding-3-small"
        return cls(model_name=model, **kwargs)
    elif backend_name == "ollama":
        model = model_name or "nomic-embed-text"
        return cls(model_name=model, **kwargs)
    elif backend_name == "http":
        return cls(model_name=model_name or "custom", **kwargs)
    elif backend_name == "fastembed":
        # v6.5.0：默认 BAAI/bge-small-en-v1.5（384 维，~33MB ONNX）
        model = model_name or FastEmbedBackend.DEFAULT_FASTEMBED_MODEL
        return cls(model_name=model, **kwargs)
    elif backend_name == "fake":
        seed = int(kwargs.pop("seed", 42))
        dim = int(kwargs.pop("dimension", DEFAULT_DIMENSION))
        # fake 无真实模型名：忽略 DEFAULT_MODEL，统一为可辨识的确定性标识
        return cls(model_name="fake-bigram-" + str(seed), seed=seed, dimension=dim, **kwargs)
    elif backend_name == "none":
        # 显式降级后端：不使用默认模型名，也不加载任何第三方推理库
        kwargs.pop("seed", None)
        return cls(model_name="none", **kwargs)
    else:
        model = model_name or DEFAULT_MODEL
        return cls(model_name=model, **kwargs)


# ===== 嵌入引擎（统一接口，兼容旧 API） =====

class EmbeddingEngine:
    """语义嵌入引擎（多后端适配器，v5.4.6 增强）

    封装多种嵌入后端，提供：
    - 文本 → 向量编码（encode / encode_batch）
    - 向量序列化（serialize / deserialize，用于 SQLite BLOB 存储）
    - 余弦相似度计算
    - 懒加载：首次 encode 时才加载模型/连接后端
    - 多后端支持：sentence-transformers / OpenAI / Ollama / 自定义 HTTP

    后端选择优先级：
    1. 构造参数 backend=
    2. 环境变量 MINDFORGE_EMBEDDING_BACKEND
    3. 默认 sentence_transformers

    使用方式：
        engine = EmbeddingEngine()  # 自动选择后端
        if engine.is_available:
            vec = engine.encode("hello world")

        # 指定后端
        engine = EmbeddingEngine(backend="openai")
        engine = EmbeddingEngine(backend="ollama", model_name="nomic-embed-text")
    """

    _instance = None
    _lock = threading.Lock()

    def __new__(cls, *args, **kwargs):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
            return cls._instance

    def __init__(self, model_name: str = "", backend: str = ""):
        if hasattr(self, "_initialized"):
            # v5.5.3 fix: 检查参数是否不同，如不同则记录警告
            requested_backend = backend or os.environ.get("MINDFORGE_EMBEDDING_BACKEND", "sentence_transformers")
            requested_model = model_name or os.environ.get("MINDFORGE_EMBEDDING_MODEL", "")
            if requested_backend != self._backend_name or (requested_model and requested_model != self._model_name):
                import logging
                logger = logging.getLogger(__name__)
                logger.warning(
                    "EmbeddingEngine is a singleton: requested backend=%s model=%s, "
                    "but using existing instance backend=%s model=%s",
                    requested_backend, requested_model, self._backend_name, self._model_name
                )
            return
        try:
            self._initialized = True
            self._backend_name = backend or os.environ.get(
                "MINDFORGE_EMBEDDING_BACKEND", "sentence_transformers")
            self._backend: Optional[EmbeddingBackend] = None
            self._model_name = model_name or os.environ.get(
                "MINDFORGE_EMBEDDING_MODEL", "")
            if not self._model_name:
                if self._backend_name == "openai":
                    self._model_name = "text-embedding-3-small"
                elif self._backend_name == "ollama":
                    self._model_name = "nomic-embed-text"
                elif self._backend_name == "fastembed":
                    # v6.5.0：本地 ONNX 轻量后端默认模型
                    self._model_name = FastEmbedBackend.DEFAULT_FASTEMBED_MODEL
                elif self._backend_name == "none":
                    self._model_name = "none"
                else:
                    self._model_name = DEFAULT_MODEL
            self._dimension = DEFAULT_DIMENSION
            self._load_attempted = False
            self._available = False
        except Exception:
            # P1 修复：初始化失败时重置单例，允许后续调用重试
            # （此前失败后 _instance 已创建但半初始化，后续调用直接拿到坏实例）
            with EmbeddingEngine._lock:
                EmbeddingEngine._instance = None
            raise

    @property
    def is_available(self) -> bool:
        """嵌入后端是否可用"""
        if not self._load_attempted:
            self._try_load()
        return self._available

    @property
    def dimension(self) -> int:
        """嵌入向量维度"""
        return self._dimension

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def backend_name(self) -> str:
        """当前后端名称"""
        return self._backend_name

    def _try_load(self):
        """懒加载嵌入后端"""
        self._load_attempted = True
        try:
            self._backend = create_backend(
                backend_name=self._backend_name,
                model_name=self._model_name,
            )
            if self._backend.is_available:
                self._dimension = self._backend.dimension
                # v5.7.8：真实模型名以实际后端为准（fake 等后端不使用默认模型）
                self._model_name = self._backend.model_name
                self._available = True
                logger.info("EmbeddingEngine 加载成功 [%s]: %s (dim=%d)",
                            self._backend_name, self._model_name, self._dimension)
            else:
                self._available = False
        except Exception as e:
            logger.warning("EmbeddingEngine 加载失败: %s", e)
            self._available = False

    def encode(self, text: str) -> Optional[List[float]]:
        """编码单条文本为向量

        Args:
            text: 输入文本

        Returns:
            嵌入向量 (List[float])，或 None（模型不可用时）
        """
        if not self.is_available or not text:
            return None
        return self._backend.encode(text)

    def encode_batch(self, texts: List[str]) -> Optional[List[List[float]]]:
        """批量编码文本为向量

        Args:
            texts: 输入文本列表

        Returns:
            嵌入向量列表，或 None（模型不可用时）
        """
        if not self.is_available or not texts:
            return None
        return self._backend.encode_batch(texts)

    @staticmethod
    def serialize(vec: List[float]) -> bytes:
        """将向量序列化为 bytes（用于 SQLite BLOB 存储）

        格式: 4 字节 float32 数组（小端序）
        """
        return struct.pack(f'<{len(vec)}f', *vec)

    @staticmethod
    def deserialize(blob: bytes) -> List[float]:
        """从 bytes 反序列化向量

        v6.5.0：array.array 快路径（C 级解包，比 struct.unpack 快数倍，
        零依赖；返回 float 列表保持接口不变）
        """
        if not blob:
            return []
        from array import array
        a = array('f')
        a.frombytes(blob[:len(blob) // 4 * 4])
        if sys.byteorder == 'big':
            a.byteswap()
        return a.tolist()

    @staticmethod
    def cosine_similarity(v1: List[float], v2: List[float]) -> float:
        """计算两个向量的余弦相似度

        v5.4.6 修复：不再假设向量已归一化，改为完整余弦相似度计算。
        降级模式或外部 API 返回的向量可能未归一化，
        之前直接点积导致相同向量返回非 1.0 的错误结果。

        Args:
            v1: 向量 1
            v2: 向量 2

        Returns:
            余弦相似度 [-1.0, 1.0]
        """
        if not v1 or not v2 or len(v1) != len(v2):
            return 0.0
        dot = sum(a * b for a, b in zip(v1, v2, strict=True))
        norm1 = sum(a * a for a in v1) ** 0.5
        norm2 = sum(b * b for b in v2) ** 0.5
        if norm1 == 0.0 or norm2 == 0.0:
            return 0.0
        return max(-1.0, min(1.0, dot / (norm1 * norm2)))

    @staticmethod
    def cosine_similarity_batch(
        query_vec: List[float],
        candidates: List[Tuple[str, List[float]]],
        top_k: int = 20
    ) -> List[Tuple[str, float]]:
        """批量计算余弦相似度并返回 top_k 结果

        v6.5.0：numpy 批量快路径（矩阵乘一次算全批），大规模库
        （数千~十万条）下比逐条循环快一个数量级；numpy 不可用时
        回退纯 Python 实现。

        Args:
            query_vec: 查询向量
            candidates: [(memory_id, embedding_vec), ...]
            top_k: 返回前 k 个结果

        Returns:
            [(memory_id, score), ...] 按分数降序
        """
        if not query_vec or not candidates:
            return []
        dim = len(query_vec)
        # v6.5.0：过滤维度不匹配项（与纯 Python 路径行为一致）
        valid = [(mid, vec) for mid, vec in candidates
                 if vec and len(vec) == dim]
        if not valid:
            return []
        try:
            import numpy as np
            q = np.asarray(query_vec, dtype=np.float32)
            qn = float(np.linalg.norm(q))
            if qn == 0:
                return []
            # 候选矩阵 (N, dim)：向量为行
            mat = np.asarray([vec for _, vec in valid], dtype=np.float32)
            norms = np.linalg.norm(mat, axis=1)
            # cos = (mat @ q_raw) / (||row|| * ||q||)
            denom = norms * qn
            ok = denom > 0
            scores = np.zeros(len(valid), dtype=np.float32)
            scores[ok] = (mat[ok] @ q) / denom[ok]
            order = np.argsort(-scores)[:top_k]
            return [(valid[i][0], float(scores[i])) for i in order]
        except ImportError:
            pass
        # 纯 Python 兜底（numpy 不可用）
        # v6.5.1：与 numpy 路径行为对齐——零范数查询向量直接返回空，
        # 不产出 0 分占位结果（无 numpy 环境如 Py3.10 CI 的正确性守卫）
        import math as _math
        qn = _math.sqrt(sum(x * x for x in query_vec))
        if qn == 0:
            return []
        scored = []
        for mem_id, vec in valid:
            score = EmbeddingEngine.cosine_similarity(query_vec, vec)
            scored.append((mem_id, score))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:top_k]
