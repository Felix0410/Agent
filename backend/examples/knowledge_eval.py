"""对固定合成文档做可选真实服务 smoke，不触碰用户的数据库。"""

import json
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from minideerflow.config import get_settings
from minideerflow.knowledge.embedding import embedding_configured
from minideerflow.main import create_app

FIXTURES = Path(__file__).resolve().parents[1] / "tests/fixtures/knowledge"


def _wait(client: TestClient, path: str, done, timeout: int):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(path)
        response.raise_for_status()
        value = response.json()
        if done(value):
            return value
        time.sleep(0.25)
    raise TimeoutError("Evaluation exceeded its wait limit")


def _matches(fact, hit) -> bool:
    page = fact.get("page")
    return (
        hit.filename == fact["filename"]
        and (page is None or page in (hit.chunk.page_numbers or ()))
        and ("section" not in fact or hit.chunk.section == fact["section"])
        and fact["text"] in hit.chunk.source_text
    )


def run_evaluation() -> None:
    """仅用合成文档；逐题报告真实时间、召回及已登记引用。"""
    settings = get_settings()
    if not (
        settings.knowledge_enabled
        and embedding_configured(settings)
        and settings.model_name
        and settings.model_api_key
        and settings.model_api_key.get_secret_value().strip()
    ):
        print("NOT_RUN_EXTERNAL_DEPENDENCY: enable knowledge and configure Embedding and ChatModel")
        return
    cases = json.loads((FIXTURES / "gold.json").read_text(encoding="utf-8"))

    # 1. 使用隔离数据目录，并从评估应用停用外部工具。
    with tempfile.TemporaryDirectory(prefix="p08-gold-") as directory:
        root = Path(directory).resolve()
        isolated = settings.model_copy(
            update={
                "runtime_db_path": root / "runtime.sqlite3",
                "checkpoint_db_path": root / "checkpoints.sqlite3",
                "workspace_root_path": root / "workspace",
                "knowledge_chroma_path": root / "chroma",
                "tavily_api_key": None,
                "mcp_config_path": None,
            }
        )
        app = create_app()
        with (
            patch("minideerflow.main.get_settings", return_value=isolated),
            TestClient(app) as client,
        ):
            # 2. 依次解析并建立真实索引，请求只包含固定的公开样本文本。
            created = client.post("/api/threads", json={"title": "Synthetic knowledge evaluation"})
            thread_id = created.raise_for_status().json()["id"]
            path = f"/api/threads/{thread_id}/documents"
            records = {}
            for name in ("meridian.pdf", "meridian-notes.md"):
                upload = client.post(
                    f"/api/threads/{thread_id}/files",
                    files={"file": (name, (FIXTURES / name).read_bytes())},
                )
                file_id = upload.raise_for_status().json()["id"]
                client.post(f"{path}/{file_id}/index").raise_for_status()
                documents = _wait(
                    client,
                    path,
                    lambda rows, file_id=file_id: any(
                        row["file_id"] == file_id and row["latest"]["status"] in {"READY", "FAILED"}
                        for row in rows
                    ),
                    180,
                )
                doc = next(row for row in documents if row["file_id"] == file_id)
                if not doc["active"]:
                    raise RuntimeError(doc["latest"]["error_code"])
                records[name] = doc["id"]

            # 3. 单独计量实际 Recall@5，并核对真实模型当前 Run 的引用有效性。
            for label, case in cases.items():
                facts = case["facts"]
                selected = [records[fact["filename"]] for fact in facts] if facts else None
                started = time.monotonic()
                hits = client.portal.call(
                    app.state.knowledge.search_chunks, thread_id, selected, case["query"], 5
                )
                elapsed_ms = round(1000 * (time.monotonic() - started))
                found = sum(any(_matches(fact, hit) for hit in hits) for fact in facts)
                question = case["question"]
                if selected:
                    question += " Please use only these document IDs: " + ", ".join(selected)
                accepted = client.post(f"/api/threads/{thread_id}/runs", json={"message": question})
                run_id = accepted.raise_for_status().json()["run_id"]
                path_to_run = f"/api/runs/{run_id}"
                final = _wait(
                    client,
                    path_to_run,
                    lambda run: (
                        run["status"]
                        in {
                            "SUCCEEDED",
                            "FAILED",
                            "CANCELLED",
                        }
                    ),
                    180,
                )
                refs = client.get(f"{path_to_run}/knowledge/evidence").raise_for_status().json()
                cited = [row for row in refs["evidence"] if row["cited"]]
                invalid = refs["invalid_reference_count"]
                unique_valid_ids = {row["id"] for row in cited}
                valid_markers = sum(
                    (final["answer"] or "").count(f"[K:{id_}]") for id_ in unique_valid_ids
                )
                print(
                    json.dumps(
                        {
                            "question": label,
                            "run_status": final["status"],
                            "error_code": final["error_code"],
                            "recall_at_5": found / len(facts) if facts else None,
                            "required_fragments": len(facts),
                            "retrieved_required_fragments": found,
                            "query_ms": elapsed_ms,
                            "valid_citation_rate": valid_markers / (valid_markers + invalid)
                            if valid_markers + invalid
                            else None,
                            "valid_markers": valid_markers,
                            "invalid_markers": invalid,
                            "answer": final["answer"],
                            "cited_excerpts": [row["chunk"]["source_text"] for row in cited],
                            "claim_support": "REQUIRES_MANUAL_REVIEW",
                        },
                        ensure_ascii=False,
                    )
                )


if __name__ == "__main__":
    run_evaluation()
