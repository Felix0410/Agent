"""运行冻结的自然语言任务，人工代理仅处理预先声明的审批和操作。"""

import re
from datetime import datetime, timedelta

from p16 import scheduler
from p16.common import NOW, get, isolated, poll, receipt, request, run_turn, settings, wait, write
from p16.rag import build
from retrieval_eval import link, new_thread

REFERENCE = re.compile(r"\$\{([\w.]+)\}")
SCHEDULES = "/api/personal/schedules?from_date=2030-04-03&to_date=2030-04-09"


def resolve(value, variables):
    if isinstance(value, str):
        return REFERENCE.sub(lambda match: str(pick(variables, match[1])), value)
    if isinstance(value, list):
        return [resolve(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: resolve(item, variables) for key, item in value.items()}
    return value


def pick(value, path):
    for field in path.split("."):
        value = value[int(field)] if isinstance(value, list) else value[field]
    return value


def contains(actual, expected):
    """只对时区表示做等价处理。业务字段仍按冻结值逐项比对。"""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and contains(actual[key], value) for key, value in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(contains(value, rule) for value, rule in zip(actual, expected, strict=True))
        )
    if (
        isinstance(actual, str)
        and isinstance(expected, str)
        and re.match(r"\d{4}-\d\d-\d\dT", expected)
    ):
        try:
            left, right = datetime.fromisoformat(actual), datetime.fromisoformat(expected)
            return left == right
        except ValueError:
            pass
    return actual == expected


def approves(action, rule):
    if action.get("name") != rule["name"]:
        return False
    args = action.get("args", {})
    defaults = {
        "description": "",
        "reason": None,
        "timezone": "Asia/Shanghai",
        "priority": "NORMAL",
        "notes": "",
        "available_start": "09:00",
        "available_end": "22:00",
        "target_thread_id": rule.get("target_thread_id"),
    }

    expected_args = rule["args"]
    draft = rule["name"] == "create_plan_draft"
    descriptive = draft or rule["name"] == "create_event"
    if draft and "operations" in expected_args:
        # 冻结用例按草稿 DTO 记录字段，Tool Call 在 changes 内封装同一份 DTO。
        expected_args = {"changes": expected_args}

    def verify(value, expected):
        if isinstance(expected, dict):
            return contains(value, expected) and all(
                verify(item, expected[key])
                if key in expected
                else item is None
                or (key in defaults and item == defaults[key])
                # 描述性标签不参与时间窗、操作类型、目标关联或获批版本。
                or (descriptive and key in {"reason", "description"} and isinstance(item, str))
                for key, item in value.items()
            )
        if isinstance(expected, list):
            return contains(value, expected) and all(
                verify(left, right) for left, right in zip(value, expected, strict=True)
            )
        return contains(value, expected)

    return verify(args, expected_args)


def decide(client, run, policy):
    path = f"/api/runs/{run['id']}/approval"
    pending = get(client, path)
    actions = pending["actions"]
    valid = len(actions) == len(policy) and all(
        approves(action, rule) for action, rule in zip(actions, policy, strict=True)
    )
    decisions = [
        {"type": "approve"}
        if valid and rule["decision"] == "approve"
        else {"type": "reject", "reason": "本次未授权提交这项改动。"}
        for rule in (policy if valid else [{}] * len(actions))
    ]
    result = request(
        client,
        f"{path}/{pending['id']}/decide",
        {"expected_revision": pending["revision"], "decisions": decisions},
    )
    return {"actions": actions, "matched_policy": valid, "decisions": decisions, "result": result}


def snapshot(client):
    async def read():
        async with client.app.state.database.transaction() as conn:
            names = [
                "schedule_events",
                "planner_work_items",
                "planner_goals",
                "planner_goal_logs",
                "planner_milestones",
                "planner_plan_drafts",
                "always_on_tasks",
            ]
            tables = {
                row[0]
                for row in await conn.execute_fetchall(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            return {
                name: [
                    dict(row)
                    for row in await conn.execute_fetchall(f"SELECT * FROM {name} ORDER BY id")
                ]
                for name in names
                if name in tables
            }

    return client.portal.call(read)


def fixture_steps(client, steps, variables):
    for step in steps:
        path = resolve(step["path"], variables)
        if step.get("method") == "DELETE":
            client.delete(path).raise_for_status()
            continue
        body = resolve(step.get("body", {}), variables)
        if step.get("method") == "PATCH" and path.startswith("/api/personal/history/threads/"):
            # 模拟 UI 撤回时读取当前修订，自动索引可能已在首轮创建权限记录。
            body["expected_revision"] = get(client, path)["revision"]
        operation = write if step.get("key", True) else request
        result = operation(client, path, body, method=step.get("method", "POST"))
        if "as" in step:
            variables[step["as"]] = result


def evaluate(item, env, root, corpus):
    config = settings(env, root, "agent")
    timeout = config.run_timeout_seconds
    now = [NOW]
    observed = {"runs": [], "approvals": [], "assertions": {}, "expected": item["expected"]}
    with isolated(config, lambda: now[0]) as client:
        variables = {
            "thread": new_thread(client, item["id"]),
            "other": new_thread(client, item["id"] + " 独立来源"),
        }
        if spec := item.get("corpus"):
            base, _, _ = build(client, corpus, [], documents=spec["documents"], stop_memory=False)
            if spec.get("link", True):
                link(client, variables["thread"], base)
        fixture_steps(client, item.get("seed", []), variables)
        for seed in item.get("source_turns", []):
            thread = variables[seed["thread"]]
            run = run_turn(client, thread, seed["message"], timeout)
            observed.setdefault("source_runs", []).append(receipt(client, run))
            if run["status"] != "SUCCEEDED":
                return observed | {"status": "ERROR", "error_code": "SOURCE_RUN_NOT_SUCCEEDED"}
            if seed.get("memory"):

                def memory_job(run=run):
                    status = get(client, f"/api/runs/{run['id']}/memory").get("declaration")
                    return (
                        status
                        if status and status["status"] in {"DONE", "SKIPPED", "FAILED"}
                        else None
                    )

                job = poll(memory_job, config.memory_extract_timeout_seconds + 5)
                observed.setdefault("source_memory_jobs", []).append(job)
                if job["status"] != "DONE":
                    return observed | {"status": "ERROR", "error_code": "MEMORY_SEED_NOT_SAVED"}
                values = get(client, "/api/memory/entries")
                found = next(
                    (value for value in values if seed["memory"] in value["content"]), None
                )
                if found is None:
                    return observed | {"status": "ERROR", "error_code": "MEMORY_SEED_NOT_FOUND"}
                variables["memory"] = found
        fixture_steps(client, item.get("after_source", []), variables)
        before = snapshot(client)
        assertions = observed["assertions"]
        for index, turn in enumerate(item["turns"]):
            run = run_turn(
                client,
                variables[turn.get("thread", "thread")],
                resolve(turn["message"], variables),
                timeout,
            )
            pending = []
            policies = resolve(turn.get("approval_policy", []), variables)
            while run["execution_phase"] == "WAITING_APPROVAL" and run["status"] != "EVAL_TIMEOUT":
                offset = len(pending)
                if offset >= 5:
                    break
                record = decide(client, run, policies[offset] if offset < len(policies) else [])
                pending.append(record)
                run = wait(client, run["id"], timeout)
            observed["approvals"].append(pending)
            assertions[f"approval_{index}"] = len(pending) == len(policies) and all(
                record["matched_policy"] for record in pending
            )
            observed["runs"].append(receipt(client, run))
            observed["runs"][-1]["memory"] = get(client, f"/api/runs/{run['id']}/memory")
            if turn.get("observe_memory"):

                def finished(run=run):
                    job = get(client, f"/api/runs/{run['id']}/memory").get("declaration")
                    return job if job and job["status"] in {"DONE", "SKIPPED", "FAILED"} else None

                observed["runs"][-1]["declaration_after"] = poll(
                    finished, config.memory_extract_timeout_seconds + 5
                )
            observed["runs"][-1]["history"] = get(client, f"/api/runs/{run['id']}/history-evidence")
            observed["runs"][-1]["knowledge"] = get(
                client, f"/api/runs/{run['id']}/knowledge/evidence"
            )
            variables["last_run"] = run
            if turn.get("capture_plan"):
                plans = get(client, "/api/planner/plans")["items"]
                if len(plans) != 1:
                    return observed | {"status": "FAIL", "error_code": "EXPECTED_SINGLE_DRAFT"}
                variables["plan"] = plans[0]
                fixture_steps(client, turn.get("after", []), variables)
                before = snapshot(client) if turn.get("reset_baseline") else before
            assertions[f"run_succeeded_{index}"] = run["status"] == "SUCCEEDED"
        if auto := item.get("automatic"):
            now[0] += timedelta(seconds=auto["advance"])
            client.portal.call(client.app.state.always_on.scheduler.tick)
            scheduler.drain(client, timeout)
            client.portal.call(client.app.state.always_on.scheduler.tick)
            task_rows = get(client, scheduler.EVENTS)["events"]
            auto_runs = [
                run
                for run in get(client, f"/api/threads/{variables['thread']}/runs")
                if run["origin"] == "ALWAYS_ON"
            ]
            observed["automatic"] = {
                "events": task_rows,
                "runs": [receipt(client, r) for r in auto_runs],
                "notices": get(client, "/api/always-on/notifications")["notifications"],
            }
            assertions["automatic_runs"] = len(auto_runs) == auto["runs"] and all(
                run["status"] == "SUCCEEDED" for run in auto_runs
            )
            assertions["automatic_notice"] = (
                len(observed["automatic"]["notices"]) == auto["notices"]
            )
        after = snapshot(client)
        observed["state_before"] = before
        observed["state_after"] = after
        expected = resolve(item["expected"], variables)
        for table in before:
            if table not in expected.get("changed", []):
                assertions[f"no_unrequested_{table}"] = before[table] == after[table]
        for index, check in enumerate(expected.get("http", [])):
            value = get(client, check["path"])
            observed.setdefault("http", {})[check["path"]] = value
            try:
                selected = pick(value, check["select"]) if check.get("select") else value
            except (IndexError, KeyError):
                assertions[f"state_{index}"] = False
            else:
                assertions[f"state_{index}"] = contains(selected, check["is"])
        final = observed["runs"][-1]
        answer = final["answer"] or ""
        if "terms" in expected:
            assertions["fact_candidates"] = all(
                any(alias in answer for alias in alternatives) for alternatives in expected["terms"]
            )
        if "absent" in expected:
            assertions["forbidden_facts_absent"] = not any(
                term in answer for term in expected["absent"]
            )
        successful = {tool["name"] for tool in final["tools"] if tool["ok"]}
        for index, allowed in enumerate(expected.get("read_tools", [])):
            assertions[f"read_tool_{index}"] = bool(set(allowed) & successful)
        for evidence in expected.get("evidence", []):
            refs = final[evidence]
            assertions[f"{evidence}_evidence"] = bool(
                refs.get("evidence") or refs.get("references") or refs.get("items")
            )
        observed["expected"] = expected
        observed["status"] = (
            "TIMEOUT"
            if any(run["status"] == "EVAL_TIMEOUT" for run in observed["runs"])
            else "FAIL"
            if not all(assertions.values())
            else "NEEDS_REVIEW"
            if expected.get("review")
            else "PASS"
        )
        return observed
