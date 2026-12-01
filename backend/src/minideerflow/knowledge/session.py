"""仅限活动 Lead Run 的检索复用和可见证据统计。"""

import asyncio
from dataclasses import dataclass, field
from hashlib import sha256

from minideerflow.knowledge.models import SearchResult


@dataclass
class RunRetrievalState:
    """逐上下文持有检索回执，检查点恢复从空状态开始。"""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cache: dict[tuple, SearchResult] = field(default_factory=dict)
    chunks: set[tuple[str, str, str]] = field(default_factory=set)
    excerpts: set[tuple] = field(default_factory=set)
    consecutive_no_gain: int = 0

    def feedback(self, visible, cache_hit):
        """统计工具实际展示的原文；同一 chunk 的更长摘录单列。"""
        previous = len(self.chunks)
        new_excerpts = 0
        for document, version, chunk, text in visible:
            if not text:
                continue
            key = document, version, chunk
            self.chunks.add(key)
            signature = (*key, sha256(text.encode()).digest())
            if signature not in self.excerpts:
                new_excerpts += 1
                self.excerpts.add(signature)
        added = len(self.chunks) - previous
        self.consecutive_no_gain = 0 if new_excerpts else self.consecutive_no_gain + 1
        hint = (
            "REVIEW_EVIDENCE"
            if new_excerpts
            else "TARGET_MISSING_FACT"
            if self.consecutive_no_gain == 1 and not cache_hit
            else "STOP_IF_NO_DISTINCT_GAP"
        )
        return {
            "cache_hit": cache_hit,
            "new_chunks": added,
            "repeated_chunks": sum(bool(row[3]) for row in visible) - added,
            "new_excerpts": new_excerpts,
            "total_unique_chunks": len(self.chunks),
            "consecutive_no_gain": self.consecutive_no_gain,
            "next_action_hint": hint,
        }
