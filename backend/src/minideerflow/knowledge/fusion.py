"""用排名融合不同检索器，保留各自分数的原始语义。"""

from collections.abc import Sequence


def reciprocal_rank_fusion(
    dense_ids: Sequence[str], sparse_ids: Sequence[str], k: int = 60, limit: int = 20
) -> list[tuple[str, float]]:
    """每路按首次出现计分，同分使用最佳排名和稳定 ID。"""
    scores: dict[str, float] = {}
    ranks: dict[str, int] = {}
    for ids in (dense_ids, sparse_ids):
        for rank, chunk_id in enumerate(dict.fromkeys(ids), 1):
            scores[chunk_id] = scores.get(chunk_id, 0) + 1 / (k + rank)
            ranks[chunk_id] = min(ranks.get(chunk_id, rank), rank)
    if not dense_ids or not sparse_ids:
        ordered = list(scores)
    else:
        ordered = sorted(scores, key=lambda key: (-scores[key], ranks[key], key))
    return [(key, scores[key]) for key in ordered[:limit]]
