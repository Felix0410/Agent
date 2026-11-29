from minideerflow.knowledge.fusion import reciprocal_rank_fusion


def test_rrf_matches_manual_ranks_and_preserves_single_branch():
    scores = reciprocal_rank_fusion(["b", "a", "b"], ["c", "a"])
    assert scores == [("a", 2 / 62), ("b", 1 / 61), ("c", 1 / 61)]
    assert reciprocal_rank_fusion([], ["b", "c", "b", "a"], limit=2) == [
        ("b", 1 / 61),
        ("c", 1 / 62),
    ]
