"""使用固定合成材料跑真实 P09 链路，每次使用隔离业务数据库。"""

import argparse
import json
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from minideerflow.config import get_settings
from minideerflow.knowledge.embedding import embedding_configured
from minideerflow.main import create_app

GOLD_PATH = Path(__file__).resolve().parents[1] / "tests/fixtures/memory/gold.json"


class Evaluation:
    def __init__(self, client):
        self.client = client

    def json(self, path):
        return self.client.get(path).raise_for_status().json()

    def wait(self, check):
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            result = check()
            if result is not None:
                return result
            time.sleep(0.15)
        raise TimeoutError("Evaluation did not reach a terminal state")

    def run(self, text):
        """新建真实 Thread 和 Run，分别保留延迟与 Provider 用量。"""
        start = time.monotonic()
        thread = (
            self.client.post("/api/threads", json={"title": "P09 synthetic evaluation"})
            .raise_for_status()
            .json()["id"]
        )
        accepted = (
            self.client.post(f"/api/threads/{thread}/runs", json={"message": text})
            .raise_for_status()
            .json()
        )
        path = f"/api/runs/{accepted['run_id']}"

        def terminal():
            run = self.json(path)
            return run if run["status"] not in {"RUNNING", "CREATED"} else None

        result = self.wait(terminal)
        if result["status"] != "SUCCEEDED":
            raise RuntimeError(result["error_code"])
        usage = self.json(path + "/usage")
        return result, {
            "latency_ms": round((time.monotonic() - start) * 1000),
            "model_calls": usage["model_calls"],
            "tool_calls": usage["tool_calls"],
        }

    def job(self, run_id, kind):
        return self.wait(
            lambda: next(
                (
                    row
                    for row in self.json("/api/memory/jobs")
                    if row["run_id"] == run_id
                    and row["kind"] == kind
                    and row["status"] not in {"RUNNING", "PENDING"}
                ),
                None,
            )
        )

    def memories(self, cases):
        results = []
        for case in cases:
            run = timing = None
            if "forget" in case:
                for entry in self.json("/api/memory/entries"):
                    if case["forget"].casefold() in entry["content"].casefold():
                        self.client.delete(f"/api/memory/entries/{entry['id']}").raise_for_status()
            else:
                run, timing = self.run(case["text"])
                job = self.job(run["id"], "DECLARATION")
                if job["status"] == "FAILED":
                    print(
                        json.dumps({"case": case["id"], "job_error": job["error_code"]}), flush=True
                    )
            entries = self.json("/api/memory/entries")
            row = {
                "case": case["id"],
                "entries": len(entries),
                "expected_entries": case["entries"],
                "passed": len(entries) == case["entries"],
            }
            if timing:
                row.update(timing)
            if case.get("expected"):
                row["value_stored"] = any(
                    case["expected"].casefold() in item["content"].casefold() for item in entries
                )
                row["passed"] = row["passed"] and row["value_stored"]
            if "recall" in case:
                refs = self.json(f"/api/runs/{run['id']}/memory")["references"]
                by_id = {item["id"]: item for item in entries}
                expected = case["recall"].casefold()
                matches = sum(
                    bool(
                        expected
                        and ref["id"] in by_id
                        and expected in by_id[ref["id"]]["content"].casefold()
                    )
                    for ref in refs
                )
                row.update(
                    {
                        "matches": matches,
                        "retrieved": len(refs),
                        "required": int(bool(expected)),
                        "answer_uses_memory": bool(
                            expected and expected in run["answer"].casefold()
                        ),
                        "obsolete_recalled": sum(
                            bool(
                                case.get("obsolete")
                                and ref["id"] in by_id
                                and case["obsolete"].casefold()
                                in by_id[ref["id"]]["content"].casefold()
                            )
                            for ref in refs
                        ),
                    }
                )
                correct = matches == 1 and row["answer_uses_memory"] if expected else not refs
                row["passed"] = row["passed"] and correct and not row["obsolete_recalled"]
            print(json.dumps(row, ensure_ascii=False), flush=True)
            results.append(row)
        return results

    def workflows(self, tasks):
        active_name = None
        results = []
        for task in tasks:
            required = (
                f" First call list_skills and then read_skill for the approved workflow {active_name}. "
                "Use that workflow for this new request."
                if active_name
                else ""
            )
            text = (
                "Complete a deterministic report using the current task's tools."
                + required
                + f" Call calculate with {task['expression']}. After receiving its result call write_text "
                f"for {task['file']}. Its exact content must be Verified total: followed by a space "
                "and the tool result. No network. Finish with a short acknowledgement."
            )
            run, timing = self.run(text)
            tools = [x["name"] for x in run["tool_calls"] if x["ok"]]
            artifacts = self.json(f"/api/threads/{run['thread_id']}/artifacts")
            selected = next((a for a in artifacts if a["display_name"] == task["file"]), None)
            actual = (
                self.client.get(
                    f"/api/artifacts/{selected['artifact_id']}",
                    params={"thread_id": run["thread_id"]},
                ).text
                if selected
                else ""
            )
            valid = actual.strip() == f"Verified total: {task['value']}"
            row = {"case": task["id"], "correct_artifact": valid, "tools": tools, **timing}
            row["passed"] = valid and {"calculate", "write_text"} <= set(tools)
            if active_name:
                row["passed"] = row["passed"] and {"list_skills", "read_skill"} <= set(tools)
            if row["passed"]:
                self.client.post(
                    f"/api/runs/{run['id']}/feedback",
                    json={
                        "rating": "POSITIVE",
                        "confirmed": True,
                        "comment": "The checked arithmetic total matched the new registered text report.",
                    },
                ).raise_for_status()
                job = self.job(run["id"], "EXPERIENCE")
                row["experience_job"] = job["status"]
                row["experience_error"] = job["error_code"]
                if job["status"] == "DONE":
                    candidate = next(
                        x
                        for x in self.json("/api/memory/skill-candidates")
                        if x["run_id"] == run["id"]
                    )
                    row["revision_candidate"] = bool(candidate["target_version"])
                    if active_name is None or task["id"] == "reuse-first":
                        approved = self.client.post(
                            f"/api/memory/skill-candidates/{candidate['id']}/approve", json={}
                        )
                        row["publish_status"] = approved.status_code
                        if approved.is_success:
                            active_name = candidate["name"]
                        row["passed"] = row["passed"] and approved.is_success
                    row["passed"] = row["passed"] and active_name is not None
                else:
                    row["passed"] = False
            print(json.dumps(row, ensure_ascii=False), flush=True)
            results.append(row)
            if not active_name:
                break
        skills = self.json("/api/memory/learned-skills")
        print(
            json.dumps(
                {
                    "approved_skill_versions": sum(len(skill["versions"]) for skill in skills),
                    "recorded_skill_loads": sum(
                        v["uses"] for skill in skills for v in skill["versions"]
                    ),
                }
            ),
            flush=True,
        )
        return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--smoke", action="store_true", help="run four memory cases and the two-task procedure"
    )
    parser.add_argument(
        "--workflow-only", action="store_true", help="rerun only the procedural chain"
    )
    args = parser.parse_args()
    settings = get_settings()
    endpoint = urlsplit(settings.embedding_base_url or "")
    if not (
        settings.model_name
        and settings.model_api_key
        and embedding_configured(settings)
        and endpoint.hostname in {"127.0.0.1", "::1", "localhost"}
    ):
        print("NOT_RUN_EXTERNAL_DEPENDENCY")
        return
    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="p09-gold-") as directory:
        root = Path(directory).resolve()
        settings = settings.model_copy(
            update={
                "memory_enabled": True,
                "experience_learning_enabled": True,
                "knowledge_enabled": False,
                "runtime_db_path": root / "runtime.sqlite3",
                "checkpoint_db_path": root / "checkpoints.sqlite3",
                "workspace_root_path": root / "workspace",
                "knowledge_chroma_path": root / "chroma",
                "mcp_config_path": None,
                "tavily_api_key": None,
            }
        )
        print(
            json.dumps(
                {
                    "dataset": gold["version"],
                    "chat": settings.model_name,
                    "embedding": settings.embedding_model,
                }
            ),
            flush=True,
        )
        with (
            patch("minideerflow.main.get_settings", return_value=settings),
            TestClient(create_app()) as client,
        ):
            evaluation = Evaluation(client)
            short = {"declare", "recall-java", "correct", "recall-python"}
            cases = [item for item in gold["memory"] if not args.smoke or item["id"] in short]
            memories = evaluation.memories(cases) if not args.workflow_only else []
            workflows = evaluation.workflows(
                gold["workflows"][:2] if args.smoke else gold["workflows"]
            )
            collections = client.app.state.memory.index.client.list_collections()
            print(
                json.dumps(
                    {
                        "profiles": [
                            x.name.removeprefix("memory_")
                            for x in collections
                            if x.name.startswith("memory_")
                        ]
                    }
                ),
                flush=True,
            )
            expected = sum(x.get("required", 0) for x in memories)
            found = sum(x.get("matches", 0) for x in memories)
            retrieved = sum(x.get("retrieved", 0) for x in memories)
            print(
                json.dumps(
                    {
                        "memory_pass": sum(x["passed"] for x in memories),
                        "memory_cases": len(memories),
                        "recall": found / expected if expected else None,
                        "precision": found / retrieved if retrieved else None,
                        "duplicate_extra_rows": sum(
                            max(0, x["entries"] - 1) for x in memories if x["case"] == "duplicate"
                        ),
                        "obsolete_recalled": sum(x.get("obsolete_recalled", 0) for x in memories),
                        "workflow_pass": sum(x["passed"] for x in workflows),
                        "workflow_cases": len(workflows),
                    }
                )
            )
            if not all(x["passed"] for x in memories + workflows):
                raise SystemExit(1)


if __name__ == "__main__":
    main()
