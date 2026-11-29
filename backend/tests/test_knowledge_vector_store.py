import asyncio

from minideerflow.knowledge.models import ChunkRecord
from minideerflow.knowledge.vector_store import ChromaIndex


def test_true_chroma_filter_sort_and_safe_delete(tmp_path):
    async def check():
        path = tmp_path / "chroma"
        store = ChromaIndex(path)
        profile = "demo-2"

        def chunk(name, version):
            return ChunkRecord(
                id=name,
                document_id="doc",
                version_id=version,
                ordinal=0,
                source_text="text",
                section=None,
                page_numbers=None,
                source_ref="text",
                source_offsets=(0, 4),
                line_range=(1, 1),
            )

        await store.upsert(
            profile, "owner", [chunk("near", "v1"), chunk("far", "v1")], [[1, 0], [0, 1]]
        )
        await store.upsert(profile, "other", [chunk("foreign", "v1")], [[1, 0]])
        await store.upsert(profile, "owner", [chunk("staged", "v2")], [[1, 0]])
        await store.verify(profile, "owner", "v1", {"near", "far"})
        hits = await ChromaIndex(path).search(profile, "owner", ["v1"], [1, 0], 5)
        assert [(hit.chunk_id, hit.distance) for hit in hits] == [("near", 0.0), ("far", 1.0)]
        assert await store.search("missing", "owner", [], [1, 0], 5) == []
        await store.delete_document(profile, "owner", "doc", "v1")
        await store.delete_document(profile, "owner", "doc", "v1")
        await store.verify(profile, "other", "v1", {"foreign"})
        await store.verify(profile, "owner", "v2", {"staged"})

    asyncio.run(check())


def test_store_survives_process_exit(tmp_path):
    import subprocess
    import sys
    import textwrap

    common = """
    import asyncio
    import sys
    from pathlib import Path

    from minideerflow.knowledge.models import ChunkRecord
    from minideerflow.knowledge.vector_store import ChromaIndex

    async def exercise():
        store = ChromaIndex(Path(sys.argv[1]))
    """
    write = """
        chunk = ChunkRecord(id="chunk", document_id="doc", version_id="ver", ordinal=0,
            source_text="text", section=None, page_numbers=None, source_ref="text",
            source_offsets=(0,4), line_range=(1,1))
        await store.upsert("demo-2", "thread", [chunk], [[1,0]])
    """
    read = """
        hits = await store.search("demo-2", "thread", ["ver"], [1,0], 5)
        assert [(hit.chunk_id, hit.distance) for hit in hits] == [("chunk", 0.0)]
    """
    for body in (write, read):
        script = textwrap.dedent(common) + textwrap.indent(textwrap.dedent(body).strip(), "    ")
        subprocess.run(
            [sys.executable, "-c", script + "\nasyncio.run(exercise())", str(tmp_path)],
            check=True,
            timeout=20,
        )
