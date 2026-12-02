"""同一真实索引上的原始查询检索和自然 Lead 问答。"""

import json
import re
from functools import partial
from time import monotonic

from p16.common import error_code, get, receipt, run_turn
from retrieval_eval import _matches, build_corpus, link, new_thread, retrieval_scores

MARKER = re.compile(r"\[K:([^\]\r\n]*)\]")


def build(client, corpus, cases, *, documents=None, stop_memory=True):
    base, profile = build_corpus(client, corpus, name="P16 合成手册", documents=documents)
    if stop_memory:
        client.portal.call(client.app.state.memory_worker.shutdown)

    async def chunks():
        async with client.app.state.database.transaction() as conn:
            rows = await conn.execute_fetchall(
                """SELECT c.id,c.source_text,c.section,c.page_numbers,f.display_name
                   FROM knowledge_chunks c JOIN knowledge_documents d ON d.active_version_id=c.version_id
                   JOIN files f ON f.id=d.file_id"""
            )
            return [
                dict(row)
                | {"filename": row["display_name"], "pages": json.loads(row["page_numbers"])}
                for row in rows
            ]

    indexed = client.portal.call(chunks)
    mapping = {
        item["id"]: [
            {row["id"] for row in indexed if _matches(fact, row)} for fact in item["required"]
        ]
        for item in cases
    }
    return base, profile, mapping


def evaluate(item, client, base, profile, groups, timeout):
    observed = {
        "profile": profile,
        "gold": item["required"],
        "answer_rule": item["answer"],
        "mapped_gold_chunks": [sorted(group) for group in groups],
    }
    thread = new_thread(client, item["id"])
    link(client, thread, base)
    started = monotonic()
    ranked = []
    try:
        result = client.portal.call(
            partial(
                client.app.state.knowledge.retrieve,
                thread,
                None,
                item["question"],
                5,
                strategy=None,
            )
        )
        ranked = [hit.chunk.id for hit in result.hits][:5]
        observed["retrieval"] = {
            "hits": [hit.chunk.model_dump(mode="json") for hit in result.hits[:5]],
            "diagnostics": result.diagnostics.model_dump(mode="json"),
        }
    except Exception as exc:  # noqa: BLE001 - 保留服务错误回执。
        observed["retrieval_error"] = error_code(exc)
    observed.update(retrieval_scores(groups, ranked, []))
    observed["retrieval_ms"] = round((monotonic() - started) * 1000, 2)
    if not all(groups):
        observed["gold_mapping_error"] = "INDEX_GOLD_UNMAPPED"

    try:
        answer_thread = new_thread(client, item["id"] + " · 自然问答")
        link(client, answer_thread, base)
        run = run_turn(
            client,
            answer_thread,
            "根据关联资料回答并注明来源，证据不足请说明。\n" + item["question"],
            timeout,
        )
        observed["run"] = receipt(client, run)
        actual = run["answer"] or ""
        observed["citation_evidence"] = get(client, f"/api/runs/{run['id']}/knowledge/evidence")
        markers = sorted(set(MARKER.findall(actual)))
        evidence = observed["citation_evidence"]
        valid = {ref.get("evidence_id") or ref.get("id") for ref in evidence.get("evidence", [])}
        observed["markers"] = markers
        observed["valid_markers"] = sorted(set(markers) & valid)
        observed["rule_terms_found"] = [value for value in item["answer"] if value in actual]
        observed["status"] = (
            "NEEDS_REVIEW"
            if run["status"] == "SUCCEEDED" and actual
            else "TIMEOUT"
            if run["status"] == "EVAL_TIMEOUT"
            else "FAIL"
        )
    except Exception as exc:  # noqa: BLE001 - 保留服务错误回执。
        observed["status"] = "ERROR"
        observed["answer_error"] = error_code(exc)
    return observed
