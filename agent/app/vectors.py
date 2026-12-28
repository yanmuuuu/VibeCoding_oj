from __future__ import annotations

import logging
import asyncio

log = logging.getLogger("miooj.agent")
COLLECTION = "question_methods"


def milvus_filter(difficulty: str | None, exclude_ids: set[int]) -> str:
    parts = []
    if difficulty in {"简单", "中等", "困难"}:
        parts.append(f'difficulty == "{difficulty}"')
    if exclude_ids:
        ids = ", ".join(str(int(question_id)) for question_id in sorted(exclude_ids))
        parts.append(f"question_id not in [{ids}]")
    return " and ".join(parts)


class MilvusVectors:
    def __init__(self, uri: str) -> None:
        self.uri = uri
        self._client = None

    def _api(self):
        if self._client is None:
            from pymilvus import MilvusClient

            self._client = MilvusClient(uri=self.uri, timeout=5)
        return self._client

    def ensure_collection(self) -> None:
        from pymilvus import DataType

        client = self._api()
        if client.has_collection(COLLECTION):
            return
        schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field("question_id", DataType.INT64, is_primary=True)
        schema.add_field("display_index", DataType.INT64)
        schema.add_field("difficulty", DataType.VARCHAR, max_length=16)
        schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=1024)
        schema.add_field("method_text", DataType.VARCHAR, max_length=8192)
        index = client.prepare_index_params()
        index.add_index(
            field_name="embedding",
            index_type="HNSW",
            metric_type="COSINE",
            params={"M": 16, "efConstruction": 200},
        )
        client.create_collection(collection_name=COLLECTION, schema=schema, index_params=index)

    async def ping(self) -> bool:
        try:
            await asyncio.to_thread(self._api().list_collections, timeout=3)
            return True
        except Exception:
            return False

    async def upsert(
        self,
        question_id: int,
        display_index: int,
        difficulty: str,
        embedding: list[float],
        method_text: str,
    ) -> None:
        await asyncio.to_thread(
            self._api().upsert, timeout=10,
            collection_name=COLLECTION,
            data=[
                {
                    "question_id": int(question_id),
                    "display_index": int(display_index),
                    "difficulty": difficulty,
                    "embedding": list(embedding),
                    "method_text": method_text[:8000],
                }
            ],
        )

    async def delete(self, question_id: int) -> None:
        await asyncio.to_thread(self._api().delete, timeout=10, collection_name=COLLECTION, ids=[int(question_id)])

    async def search(
        self,
        embedding: list[float],
        limit: int,
        difficulty: str | None,
        exclude_ids: set[int],
    ) -> list[int]:
        expr = milvus_filter(difficulty, exclude_ids)
        result = await asyncio.to_thread(
            self._api().search, timeout=5,
            collection_name=COLLECTION,
            data=[list(embedding)],
            limit=limit,
            filter=expr or None,
            output_fields=["question_id"],
            search_params={"metric_type": "COSINE", "params": {"ef": 64}},
        )
        hits = result[0] if result else []
        ids = []
        for hit in hits:
            if isinstance(hit, dict):
                value = hit.get("id", hit.get("question_id"))
            else:
                value = getattr(hit, "id", None)
            if value is not None:
                ids.append(int(value))
        return ids
