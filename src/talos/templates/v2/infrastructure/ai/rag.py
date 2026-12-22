"""外部 RAG 知识库检索客户端：复用共享连接池与全仓受控并发原语。"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx
from loguru import logger
from pydantic import BaseModel, Field

from infrastructure.concurrency import run_bounded
from infrastructure.config import AppSettings, get_kb_search_params


class RAGSearchError(Exception):
    """知识库检索失败异常（网络错误、HTTP 错误或业务返回非 0 码）。"""


class KBHit(BaseModel):
    """单条知识库命中片段。"""

    chunk_id: str = Field(default="")
    content: str = Field(default="")
    source: str = Field(default="")
    score: float = Field(default=0.0)
    doc_id: str = Field(default="")
    collection: str = Field(default="")


@dataclass(frozen=True, slots=True)
class _KBTarget:
    """单个知识库检索目标及透传召回参数。"""

    collection: str
    params: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _RetrievalPlan:
    """多库并发检索计划。"""

    targets: list[_KBTarget]
    top_n: int


def _normalize_content(content: str) -> str:
    """去除空白字符用于跨库内容去重。"""
    return "".join(content.split())


def _parse_retrieval_plan(raw: dict[str, Any]) -> _RetrievalPlan:
    """解析多库 targets 格式与旧版单库扁平配置格式。"""
    top_n = int(raw.get("top_n") or 0)
    raw_targets = raw.get("targets")
    if raw_targets is None:
        params = {k: v for k, v in raw.items() if k != "top_n"}
        collection = str(params.pop("collection", "") or "").strip()
        targets = [_KBTarget(collection=collection, params=params)] if collection else []
        return _RetrievalPlan(targets=targets, top_n=top_n)
    if not isinstance(raw_targets, list):
        raise TypeError("KB search params field 'targets' must be a JSON array")

    targets: list[_KBTarget] = []
    for item in raw_targets:
        if not isinstance(item, dict):
            raise TypeError("KB search params 'targets' items must be JSON objects")
        collection = str(item.get("collection") or "").strip()
        if not collection:
            continue
        params = {k: v for k, v in item.items() if k != "collection"}
        targets.append(_KBTarget(collection=collection, params=params))
    return _RetrievalPlan(targets=targets, top_n=top_n)


def _keep_higher_score(store: dict[str, KBHit], key: str, hit: KBHit) -> None:
    """同键命中仅保留相关性得分更高者。"""
    existing = store.get(key)
    if existing is None or hit.score > existing.score:
        store[key] = hit


def deduplicate_hits(hits: list[KBHit]) -> list[KBHit]:
    """先按 (collection, chunk_id) 再按归一化正文去重，保留最高分片段。"""
    by_chunk: dict[str, KBHit] = {}
    by_content: dict[str, KBHit] = {}
    for hit in hits:
        if hit.chunk_id:
            _keep_higher_score(by_chunk, f"{hit.collection}|{hit.chunk_id}", hit)
            continue
        content_key = _normalize_content(hit.content)
        if content_key:
            _keep_higher_score(by_content, content_key, hit)

    merged = dict(by_content)
    for hit in by_chunk.values():
        key = _normalize_content(hit.content) or f"chunk:{hit.collection}|{hit.chunk_id}"
        _keep_higher_score(merged, key, hit)
    return list(merged.values())


def merge_rank_hits(hits: list[KBHit], top_n: int) -> list[KBHit]:
    """去重后按 score 降序排列并按 top_n 截断。"""
    ranked = sorted(deduplicate_hits(hits), key=lambda item: item.score, reverse=True)
    return ranked[:top_n] if top_n > 0 else ranked


def _parse_hits(payload: dict[str, Any], default_collection: str = "") -> list[KBHit]:
    """解析 RAG 服务响应报文 data.hits 列表。"""
    raw_hits = (payload.get("data") or {}).get("hits") or []
    hits: list[KBHit] = []
    for raw in raw_hits:
        if not isinstance(raw, dict):
            continue
        content = str(raw.get("assembled_context") or raw.get("content") or "").strip()
        hits.append(
            KBHit(
                chunk_id=str(raw.get("chunk_id") or ""),
                content=content,
                source=str(raw.get("source") or raw.get("doc_name") or ""),
                score=float(raw.get("score") or 0.0),
                doc_id=str(raw.get("doc_id") or ""),
                collection=str(raw.get("collection") or default_collection),
            )
        )
    return hits


async def _post_retrieve(
    http_client: httpx.AsyncClient,
    *,
    url: str,
    api_key: str,
    body: dict[str, Any],
    timeout_seconds: float,
) -> dict[str, Any]:
    """发送检索 HTTP 请求并校验状态码与业务返回码。"""
    headers = {"X-API-Key": api_key} if api_key else {}
    try:
        response = await http_client.post(
            url, json=body, headers=headers, timeout=timeout_seconds
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        raise RAGSearchError(f"KB search request failed: {exc}") from exc

    if not isinstance(payload, dict) or payload.get("code") != 0:
        code = payload.get("code") if isinstance(payload, dict) else None
        msg = payload.get("msg") if isinstance(payload, dict) else "invalid response"
        raise RAGSearchError(f"KB search business error: code={code} msg={msg}")
    return payload


class RAGClient:
    """多知识库客户端并发检索与客户端融合去重。"""

    def __init__(
        self,
        module: str,
        *,
        settings: AppSettings,
        http_client: httpx.AsyncClient,
        search_params: dict[str, Any] | None = None,
    ) -> None:
        self.module = module
        self._settings = settings
        self._http_client = http_client
        self._base_url = settings.kb_base_url.rstrip("/")
        raw_params = (
            search_params if search_params is not None else get_kb_search_params(module)
        )
        self._plan = _parse_retrieval_plan(raw_params)

    @property
    def configured(self) -> bool:
        """是否已配置知识库服务地址。"""
        return bool(self._base_url)

    async def search(
        self,
        query: str,
        *,
        extra_body: dict[str, Any] | None = None,
    ) -> list[KBHit]:
        """并发检索全部配置目标；部分库失败不中断，全部失败则抛出 RAGSearchError。"""
        if not self.configured:
            raise RAGSearchError("KB base url not configured")
        if not self._plan.targets:
            return []

        async def _search_one(target: _KBTarget) -> list[KBHit]:
            url = f"{self._base_url}{self._settings.kb_search_path}"
            body = {**target.params, "collection": target.collection, "query": query}
            if extra_body:
                body.update(extra_body)
            payload = await _post_retrieve(
                self._http_client,
                url=url,
                api_key=self._settings.kb_api_key,
                body=body,
                timeout_seconds=self._settings.kb_timeout_seconds,
            )
            return _parse_hits(payload, default_collection=target.collection)

        started = time.perf_counter()
        results = await run_bounded(
            self._plan.targets,
            _search_one,
            limit=self._settings.kb_search_concurrency,
            return_exceptions=True,
        )
        hits = self._merge_target_results(results)
        logger.info(
            "rag_search_completed module={} targets={} hits={} duration_ms={}",
            self.module,
            len(self._plan.targets),
            len(hits),
            int((time.perf_counter() - started) * 1000),
        )
        return hits

    def _merge_target_results(self, results: list[list[KBHit] | BaseException]) -> list[KBHit]:
        """聚合各目标检索结果并记录局部失败，全部失败时抛出异常。"""
        merged: list[KBHit] = []
        failures: list[BaseException] = []
        for target, result in zip(self._plan.targets, results):
            if isinstance(result, BaseException):
                failures.append(result)
                logger.warning(
                    "KB target search failed module={} collection={} error={}",
                    self.module,
                    target.collection,
                    result,
                )
                continue
            merged.extend(result)

        if len(failures) == len(self._plan.targets):
            first = failures[0]
            if isinstance(first, RAGSearchError):
                raise first
            raise RAGSearchError(f"KB search failed: {first}") from first
        return merge_rank_hits(merged, self._plan.top_n)


class RAGMultiClient:
    """服务端多库联合检索客户端（/api/v1/retrieve/multi）。"""

    def __init__(
        self,
        module: str,
        *,
        settings: AppSettings,
        http_client: httpx.AsyncClient,
        search_params: dict[str, Any] | None = None,
    ) -> None:
        self.module = module
        self._settings = settings
        self._http_client = http_client
        self._base_url = settings.kb_base_url.rstrip("/")
        raw = search_params if search_params is not None else get_kb_search_params(module)
        raw_collections = raw.get("collections") or []
        if not isinstance(raw_collections, list):
            raise TypeError("KB multi search params 'collections' must be a JSON array")
        self._collections = [str(item).strip() for item in raw_collections if str(item).strip()]
        self._params = {k: v for k, v in raw.items() if k != "collections"}

    @property
    def configured(self) -> bool:
        """是否已配置知识库服务地址。"""
        return bool(self._base_url)

    async def search(
        self,
        query: str,
        *,
        extra_body: dict[str, Any] | None = None,
    ) -> list[KBHit]:
        """发起单次服务端多库联合检索并返回命中片段列表。"""
        if not self.configured:
            raise RAGSearchError("KB base url not configured")
        if not self._collections:
            return []
        url = f"{self._base_url}{self._settings.kb_multi_search_path}"
        body = {**self._params, "collections": self._collections, "query": query}
        if extra_body:
            body.update(extra_body)
        started = time.perf_counter()
        payload = await _post_retrieve(
            self._http_client,
            url=url,
            api_key=self._settings.kb_api_key,
            body=body,
            timeout_seconds=self._settings.kb_timeout_seconds,
        )
        hits = _parse_hits(payload)
        logger.info(
            "rag_search_completed module={} collections={} hits={} duration_ms={}",
            self.module,
            len(self._collections),
            len(hits),
            int((time.perf_counter() - started) * 1000),
        )
        return hits
