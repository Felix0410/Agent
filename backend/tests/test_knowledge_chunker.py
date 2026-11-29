import pytest

from minideerflow.knowledge.chunker import chunk_document
from minideerflow.knowledge.models import KnowledgeError, ParsedDocument, SourceBlock


def test_stable_literal_sources():
    text = "坐标" * 300 + "\r\n" + "𠮷" * 513 + "\n"
    parsed = ParsedDocument((SourceBlock(text, "text", "地图", first_line=7),), "test")
    chunks = chunk_document(parsed, "doc", "ver")
    assert chunks == chunk_document(parsed, "doc", "ver")
    assert chunks[-1].source_offsets[1] == len(text)
    last = 0
    for chunk in chunks:
        start, end = chunk.source_offsets
        assert 0 <= start <= last < end
        assert 0 < len(chunk.source_text) <= 1200
        assert len(chunk.source_text.encode()) <= 1600
        assert text[start:end] == chunk.source_text
        assert chunk.line_range is not None and 7 <= chunk.line_range[0] <= chunk.line_range[1] <= 8
        last = end
    with pytest.raises(KnowledgeError) as exc:
        chunk_document(parsed, "doc", "ver", max_chunks=1)
    assert exc.value.code == "DOCUMENT_CHUNK_LIMIT"
