import json
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_knowledge_tools import ask, call_tool, index_document
from test_lead import ScriptedModel

from minideerflow.main import create_app


class AgenticModel(ScriptedModel):
    """独立 grader 与正常图分别发出可观察的结果。"""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        system = str(messages[0].content)
        last = messages[-1]
        if system.startswith("Assess whether"):
            rows = json.loads(last.content)["evidence"]
            answer = AIMessage(
                content=json.dumps(
                    {
                        "verdict": "PARTIAL",
                        "supported_ids": [rows[0]["id"]],
                        "missing_points": ["The lantern locker is missing."],
                        "suggested_queries": ["copper lantern storage"],
                    }
                )
            )
        else:
            user = next(str(m.content) for m in reversed(messages) if isinstance(m, HumanMessage))
            if user == "ordinary":
                answer = AIMessage(content="ordinary reply")
            elif user == "forged" and not isinstance(last, ToolMessage):
                answer = call_tool(
                    "assess_knowledge_evidence",
                    {"question": "compare", "evidence_ids": [str(uuid4())]},
                    "assess-fake",
                )
            elif user == "forged":
                answer = AIMessage(content=last.content)
            elif isinstance(last, ToolMessage) and last.name == "assess_knowledge_evidence":
                report = json.loads(last.content)
                assert report["verdict"] == "PARTIAL"
                answer = call_tool(
                    "search_knowledge",
                    {"query": report["suggested_queries"][0], "top_k": 1},
                    "gap-search",
                )
            elif isinstance(last, ToolMessage) and last.name == "search_knowledge":
                hits = json.loads(last.content)["hits"]
                if last.tool_call_id == "first":
                    answer = call_tool(
                        "assess_knowledge_evidence",
                        {
                            "question": "Where are the compass and lantern?",
                            "evidence_ids": [hits[0]["id"]],
                        },
                        "grade",
                    )
                else:
                    original = next(
                        msg
                        for msg in messages
                        if isinstance(msg, ToolMessage) and msg.tool_call_id == "first"
                    )
                    first_hit = json.loads(original.content)["hits"][0]
                    answer = AIMessage(
                        content=f"Compass: cabinet 17 [K:{first_hit['id']}]; lantern: locker 6 [K:{hits[0]['id']}]"
                    )
            else:
                answer = call_tool("search_knowledge", {"query": "compass", "top_k": 1}, "first")
        return ChatResult(generations=[ChatGeneration(message=answer)])


def test_agent_learns_actual_gap_and_runs_another_search(fake_embeddings):
    app = create_app()
    with TestClient(app) as client:
        app.state.runner.model_factory = lambda _: AgenticModel(responses=[])
        thread = client.post("/api/threads", json={}).json()["id"]
        index_document(client, thread, b"The violet compass is in cabinet 17.", "compass.txt")
        index_document(client, thread, b"The copper lantern is in locker 6.", "lantern.txt")
        plain = ask(client, app, thread, "ordinary")
        assert plain["tool_calls"] == []
        # 保持该线程历史简洁，检索脚本须产生真实 ToolNode 轨迹。
        run = ask(client, app, thread, "compare")
        names = [row["name"] for row in run["tool_calls"]]
        assert names == ["search_knowledge", "assess_knowledge_evidence", "search_knowledge"]
        assert run["tool_calls"][-1]["args"]["query"] == "copper lantern storage"
        result = client.get(f"/api/runs/{run['id']}/knowledge/evidence").json()
        assert result["invalid_reference_count"] == 0
        assert {row["filename"] for row in result["evidence"] if row["cited"]} == {
            "compass.txt",
            "lantern.txt",
        }
        usage = client.get(f"/api/runs/{run['id']}/usage").json()
        assert usage["model_calls"] == 5 and usage["tool_calls"] == 3
        forged = ask(client, app, thread, "forged")
        assert forged["answer"].startswith("ERROR[INVALID_KNOWLEDGE_EVIDENCE]")
        assert client.get(f"/api/runs/{forged['id']}/usage").json()["model_calls"] == 2
