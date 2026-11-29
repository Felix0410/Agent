"""固定金标覆盖真实 PDF/MD、Chroma、运行时和来源追溯。"""

import json
import re
from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_knowledge_api import wait_document
from test_knowledge_tools import ask, call_tool, index_document
from test_lead import ScriptedModel

from minideerflow.main import create_app
from minideerflow.runtime import runner

FIXTURES = Path(__file__).parent / "fixtures/knowledge"
GOLD = json.loads((FIXTURES / "gold.json").read_text(encoding="utf-8"))
_IDS = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class GoldenKnowledgeModel(ScriptedModel):
    """根据固定问题发出真实 Tool Call；只从本轮回执复制事实和 ID。"""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        last = messages[-1]
        if not any(message.type == "system" for message in messages):
            reply = AIMessage(content="Synthetic summary: prior questions about Meridian.")
        else:
            question = next(
                str(message.content)
                for message in reversed(messages)
                if isinstance(message, HumanMessage)
            )
            label = question.split()[0]
            gold = GOLD.get(label)
            if gold is None:
                reply = AIMessage(content="普通问答完成")
            elif isinstance(last, ToolMessage):
                hits = json.loads(last.content)["hits"]
                matches = [
                    f"{fact['text']} [K:{hit['id']}]"
                    for fact in gold["facts"]
                    for hit in hits
                    if hit["filename"] == fact["filename"] and fact["text"] in hit["source_text"]
                ]
                answer = " ".join(matches) if matches else "资料不足，无法确认该事实。"
                if label == "compare" and len(matches) == 2:
                    answer += " 两份资料的信标代码互相冲突。"
                reply = AIMessage(content=answer)
            else:
                args = {"query": gold["query"]}
                if scope := _IDS.findall(question):
                    args["document_ids"] = scope
                reply = call_tool("search_knowledge", args, f"lookup-{last.id}")
        return ChatResult(generations=[ChatGeneration(message=reply)])


def references(client, run):
    response = client.get(f"/api/runs/{run['id']}/knowledge/evidence")
    assert response.status_code == 200, response.text
    return response.json()


def verify_facts(client, run, label):
    ref = references(client, run)
    assert ref["invalid_reference_count"] == 0
    cited = [item for item in ref["evidence"] if item["cited"]]
    assert len(cited) == len(GOLD[label]["facts"])
    for fact in GOLD[label]["facts"]:
        (hit,) = [row for row in cited if row["filename"] == fact["filename"]]
        assert fact["text"] in hit["chunk"]["source_text"]
        assert fact["text"] in run["answer"]
        if "page" in fact:
            assert hit["chunk"]["page_numbers"] == [fact["page"]]
        if "section" in fact:
            assert hit["chunk"]["section"] == fact["section"]
            assert hit["chunk"]["page_numbers"] is None
    return ref


def test_gold_multidocument_run_history_and_restart(fake_embeddings, monkeypatch):
    monkeypatch.setattr(runner, "build_chat_model", lambda _: GoldenKnowledgeModel(responses=[]))
    app = create_app()
    with TestClient(app) as client:
        thread = client.post("/api/threads", json={"title": "Meridian"}).json()["id"]
        other = client.post("/api/threads", json={}).json()["id"]
        pdf = index_document(
            client, thread, (FIXTURES / "meridian.pdf").read_bytes(), "meridian.pdf"
        )
        md = index_document(
            client, thread, (FIXTURES / "meridian-notes.md").read_bytes(), "meridian-notes.md"
        )
        index_document(client, other, b"The Meridian beacon code is indigo.", "other-thread.txt")

        ordinary = ask(client, app, thread, "hello")
        assert ordinary["tool_calls"] == []
        assert references(client, ordinary)["evidence"] == []
        single = ask(client, app, thread, "single " + pdf["id"])
        before = verify_facts(client, single, "single")
        assert {hit["filename"] for hit in before["evidence"]} == {"meridian.pdf"}
        compare = ask(client, app, thread, f"compare {pdf['id']} {md['id']}")
        compared = verify_facts(client, compare, "compare")
        assert "互相冲突" in compare["answer"]
        assert {hit["thread_id"] for hit in compared["evidence"]} == {thread}

        followup = ask(client, app, thread, "followup " + md["id"])
        result = verify_facts(client, followup, "followup")
        assert {hit["filename"] for hit in result["evidence"]} == {"meridian-notes.md"}
        unknown = ask(client, app, thread, "unknown")
        verify_facts(client, unknown, "unknown")
        assert "资料不足" in unknown["answer"]
        assert "[K:" not in unknown["answer"]

    restarted = create_app()
    with TestClient(restarted) as client:
        assert references(client, single) == before
        assert references(client, compare) == compared
        again = ask(client, restarted, thread, "followup " + md["id"])
        after = verify_facts(client, again, "followup")
        assert {hit["id"] for hit in after["evidence"]}.isdisjoint(
            row["id"] for row in result["evidence"]
        )

        rebuild = client.post(f"/api/threads/{thread}/documents/{pdf['file_id']}/index")
        assert rebuild.status_code == 202, rebuild.text
        version = wait_document(client, thread, "READY", pdf["file_id"])["active_version_id"]
        assert version != pdf["active_version_id"]
        repeated = ask(client, restarted, thread, "single " + pdf["id"])
        assert {
            item["chunk"]["version_id"]
            for item in verify_facts(client, repeated, "single")["evidence"]
        } == {version}
        assert (
            client.delete(f"/api/threads/{thread}/documents/{pdf['id']}/index").status_code == 204
        )
        assert references(client, single) == before
        assert references(client, compare) == compared
        removed = ask(client, restarted, thread, "single " + pdf["id"])
        assert references(client, removed)["evidence"] == []
        assert "资料不足" in removed["answer"]
