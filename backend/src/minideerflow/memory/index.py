"""复用 Chroma 客户端与 Embedding，在独立集合存放记忆派生向量。"""

from collections import defaultdict

from minideerflow.knowledge.vector_store import _chroma_call


class MemoryIndex:
    def __init__(self, client, embedding):
        self.client = client
        self.embedding = embedding

    def _write(self, profile, entry, vector):
        collection = self.client.get_or_create_collection(
            "memory_" + profile,
            embedding_function=None,
            configuration={"hnsw": {"space": "cosine"}},
        )
        collection.upsert(
            ids=[f"{entry['id']}:{entry['revision']}"],
            embeddings=[vector],
            metadatas=[
                {
                    "owner": "local",
                    "memory_id": entry["id"],
                    "revision": entry["revision"],
                    "kind": entry["kind"],
                }
            ],
        )

    async def upsert(self, entry):
        """先生成向量，再写入当前 SQLite revision 的派生索引。"""
        (vector,) = await self.embedding.embed_documents(
            [f"{entry['scope_key']}: {entry['attribute']}: {entry['content']}"]
        )
        profile = self.embedding.profile(len(vector))
        await _chroma_call(self._write, profile, entry, vector)
        return profile

    def _query(self, profile, vector):
        from chromadb.errors import NotFoundError

        try:
            collection = self.client.get_collection("memory_" + profile, embedding_function=None)
        except NotFoundError:
            return []
        response = collection.query(
            query_embeddings=[vector],
            n_results=5,
            where={"owner": "local"},
            include=["distances"],
        )
        return list(zip(response["ids"][0], response["distances"][0], strict=True))

    async def query(self, text):
        vector = await self.embedding.embed_query(text)
        profile = self.embedding.profile(len(vector))
        return profile, await _chroma_call(self._query, profile, vector)

    def _missing_entries(self, entries):
        from chromadb.errors import NotFoundError

        profiles = defaultdict(dict)
        missing = set()
        for entry in entries:
            if entry["index_status"] != "READY" or not entry["index_profile"]:
                missing.add(entry["id"])
            else:
                profiles[entry["index_profile"]][f"{entry['id']}:{entry['revision']}"] = entry["id"]
        for profile, keys in profiles.items():
            try:
                collection = self.client.get_collection(
                    "memory_" + profile, embedding_function=None
                )
                existing = set(collection.get(ids=list(keys), include=[])["ids"])
            except NotFoundError:
                existing = set()
            missing.update(keys[key] for key in keys.keys() - existing)
        return missing

    async def missing_entries(self, entries):
        """检测缺集合或缺版本，不向 Embedding Provider 发送正文。"""
        return await _chroma_call(self._missing_entries, entries)

    def _purge(self, memory_id, revision):
        for item in self.client.list_collections():
            if not item.name.startswith("memory_"):
                continue
            collection = self.client.get_collection(item.name, embedding_function=None)
            filters = [{"owner": "local"}, {"memory_id": memory_id}]
            if revision is not None:
                filters.append({"revision": {"$ne": revision}})
            collection.delete(where={"$and": filters})

    async def purge(self, memory_id, revision=None):
        """删除指定记忆的全部向量或旧 revision，不触及知识文档集合。"""
        await _chroma_call(self._purge, memory_id, revision)
