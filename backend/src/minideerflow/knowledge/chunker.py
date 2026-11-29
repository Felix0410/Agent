"""按文档的原始结构生成确定性原文切片。"""

import hashlib
import json
from bisect import bisect_right
from itertools import accumulate

from minideerflow.knowledge.models import ChunkRecord, KnowledgeError, ParsedDocument

CHUNKER_VERSION = "source-slice-v1"


def chunk_document(
    parsed: ParsedDocument, document_id: str, version_id: str, max_chunks: int = 2000
) -> list[ChunkRecord]:
    """在同一来源块中切分，保留真实字符位置和行号。"""
    chunks = []
    for block in parsed.blocks:
        line_ends = (
            list(accumulate(map(len, block.text.splitlines(keepends=True))))
            if block.first_line is not None
            else []
        )
        start = 0
        while start < len(block.text):
            # 1. 先应用字符和 UTF-8 字节上限，优先在后半段的文本边界断开。
            window = block.text[start : start + 1200]
            window = window.encode()[:1600].decode(errors="ignore")
            end = start + len(window)
            if end < len(block.text):
                boundary = max(window.rfind("\n"), window.rfind(" "), window.rfind("。"))
                if boundary >= len(window) // 2:
                    end = start + boundary + 1
            source = block.text[start:end]
            if len(chunks) >= max_chunks:
                raise KnowledgeError("DOCUMENT_CHUNK_LIMIT", "Document chunk limit exceeded", 413)

            # 2. PDF 偏移相对 Docling 元素，文本偏移相对完整文件。
            line_range = None
            if block.first_line is not None:
                line_range = (
                    block.first_line + bisect_right(line_ends, start),
                    block.first_line + bisect_right(line_ends, end - 1),
                )
            offsets = (block.offset + start, block.offset + end)
            identity = (
                document_id,
                version_id,
                len(chunks),
                hashlib.sha256(source.encode()).hexdigest(),
                block.source_ref,
                offsets,
                block.page_numbers,
                line_range,
            )
            chunks.append(
                ChunkRecord(
                    id=hashlib.sha256(json.dumps(identity).encode()).hexdigest(),
                    document_id=document_id,
                    version_id=version_id,
                    ordinal=len(chunks),
                    source_text=source,
                    section=block.section,
                    page_numbers=block.page_numbers,
                    source_ref=block.source_ref,
                    source_offsets=offsets,
                    line_range=line_range,
                )
            )
            # 3. 重叠不得吞掉前进量，最后一段到达原文末尾即停止。
            if end == len(block.text):
                break
            start = end - min(150, (end - start) // 2)
    return chunks
