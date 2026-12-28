from __future__ import annotations

import logging
from typing import AsyncIterator

import httpx
from langchain_core.documents import BaseDocumentCompressor, Document
from langchain_core.embeddings import Embeddings
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from .config import Settings
from .errors import ModelError, ThinkingEnabledError

log = logging.getLogger("miooj.agent")


def build_langchain_chat(settings: Settings) -> ChatOpenAI:
    return ChatOpenAI(
        model=settings.chat_model,
        api_key=settings.chat_api_key or "missing",
        base_url=settings.chat_base_url,
        timeout=settings.chat_timeout,
        max_retries=0,
        extra_body={"thinking": {"type": "disabled"}},
    )


def _to_messages(messages: list[dict]) -> list:
    converted = []
    for message in messages:
        content = message["content"]
        role = message["role"]
        if role == "system":
            converted.append(SystemMessage(content=content))
        elif role == "assistant":
            converted.append(AIMessage(content=content))
        else:
            converted.append(HumanMessage(content=content))
    return converted


def _reject_thinking(message) -> None:
    reasoning = getattr(message, "reasoning_content", None)
    extra = getattr(message, "additional_kwargs", None) or {}
    if not reasoning and isinstance(extra, dict):
        reasoning = extra.get("reasoning_content")
    content = getattr(message, "content", None)
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") in {"reasoning", "thinking"}:
                raise ThinkingEnabledError()
    if reasoning:
        raise ThinkingEnabledError()


def _content_text(message) -> str:
    content = getattr(message, "content", "")
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text") or "")
        return "".join(parts)
    return str(content)


class DeepSeekChat:
    """LangChain 对话模型。思考模式关不掉就失败，不会改用思考模式重试。"""

    def __init__(self, model: ChatOpenAI) -> None:
        self.model = model

    async def complete(self, messages: list[dict]) -> str:
        try:
            result = await self.model.ainvoke(_to_messages(messages), temperature=0)
        except (ModelError, ThinkingEnabledError):
            raise
        except Exception as exc:
            raise ModelError(type(exc).__name__) from exc
        _reject_thinking(result)
        text = _content_text(result).strip()
        if not text:
            raise ModelError("empty")
        return text

    async def stream(self, messages: list[dict]) -> AsyncIterator[str]:
        try:
            async for chunk in self.model.astream(_to_messages(messages)):
                _reject_thinking(chunk)
                text = _content_text(chunk)
                if text:
                    yield text
        except (ModelError, ThinkingEnabledError):
            raise
        except Exception as exc:
            raise ModelError(type(exc).__name__) from exc


class QwenEmbeddings(Embeddings):
    """千问嵌入。问句原样发送，并显式要求 1024 维。"""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.model = settings.embedding_model
        self.base_url = settings.embedding_base_url.rstrip("/")
        self.api_key = settings.embedding_api_key
        self.timeout = settings.embed_timeout
        self.dimensions = 1024
        self._client = client

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError

    def embed_query(self, text: str) -> list[float]:
        raise NotImplementedError

    async def aembed_query(self, text: str) -> list[float]:
        client = self._client or httpx.AsyncClient(timeout=self.timeout)
        close = self._client is None
        try:
            response = await client.post(
                self.base_url + "/embeddings",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={"model": self.model, "input": text, "dimensions": self.dimensions},
            )
            if response.status_code != 200:
                raise ModelError("embed")
            vector = response.json()["data"][0]["embedding"]
        except ModelError:
            raise
        except Exception as exc:
            raise ModelError(type(exc).__name__) from exc
        finally:
            if close:
                await client.aclose()
        if len(vector) != self.dimensions:
            raise ModelError("dimensions")
        return vector


class EmbeddingClient:
    def __init__(self, embeddings: QwenEmbeddings) -> None:
        self.embeddings = embeddings

    async def embed(self, text: str) -> list[float]:
        return await self.embeddings.aembed_query(text)


class QwenReranker(BaseDocumentCompressor):
    """文本排序。只给候选打分，不生成给用户看的文字。"""

    model_name: str = ""
    url: str = ""
    api_key: str = ""
    timeout: float = 20

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None, **kwargs) -> None:
        super().__init__(
            model_name=settings.rerank_model,
            url=settings.rerank_url,
            api_key=settings.rerank_api_key,
            timeout=settings.rerank_timeout,
        )
        object.__setattr__(self, "_http", client)

    def compress_documents(self, documents: list[Document], query: str, callbacks=None) -> list[Document]:
        raise NotImplementedError

    async def acompress_documents(self, documents: list[Document], query: str, callbacks=None) -> list[Document]:
        scores = await self.rerank(query, [document.page_content for document in documents])
        order = sorted(range(len(documents)), key=lambda index: scores[index], reverse=True)
        return [documents[index] for index in order]

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        client = self._http or httpx.AsyncClient(timeout=self.timeout)
        close = self._http is None
        try:
            response = await client.post(
                self.url,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "model": self.model_name,
                    "input": {"query": query, "documents": documents},
                    "parameters": {"return_documents": False, "top_n": len(documents)},
                },
            )
            if response.status_code != 200:
                raise ModelError("rerank")
            rows = response.json().get("output", {}).get("results", [])
        except ModelError:
            raise
        except Exception as exc:
            raise ModelError(type(exc).__name__) from exc
        finally:
            if close:
                await client.aclose()
        scores = [-1.0] * len(documents)
        for row in rows:
            index = row.get("index")
            if isinstance(index, int) and 0 <= index < len(scores):
                scores[index] = float(row.get("relevance_score") or 0)
        return scores


def build_models(settings: Settings):
    chat = DeepSeekChat(build_langchain_chat(settings))
    embedder = EmbeddingClient(QwenEmbeddings(settings))
    reranker = QwenReranker(settings)
    return chat, embedder, reranker
