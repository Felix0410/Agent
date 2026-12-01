"""限定偏好适用任务域；无匹配时交回现有语义与本地相关召回。"""

import re

from minideerflow.memory.models import normalized

_DOMAINS = {
    "schedule": (
        "日程",
        "安排",
        "日历",
        "行程",
        "会议计划",
        "schedule",
        "calendar",
        "agenda",
        "itinerary",
    ),
    "study": ("学习", "复习", "课程", "练习", "study", "review", "lesson", "practice"),
    "presentation": (
        "整理",
        "汇总",
        "列出",
        "展示",
        "总结",
        "格式",
        "summarize",
        "summary",
        "summaries",
        "organize",
        "format",
        "present",
    ),
}
_FORMAT_FIELDS = (
    "格式",
    "输出",
    "展示",
    "排版",
    "format",
    "output",
    "response_format",
    "presentation",
)
_FORMS = ("表格", "列表", "要点", "简洁", "清单", "table", "bullet", "list", "concise")
_GLOBAL = {"global", "all", "全局"}
_TASK_SUMMARY = ("活动", "行动项", "activity", "action item")


def _has(text, words):
    return any(
        bool(re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", text))
        if word.isascii()
        else word in text
        for word in words
    )


def _domains(text):
    return {name for name, words in _DOMAINS.items() if _has(text, words)}


def _priority(query_domains, row):
    if row["kind"] != "PREFERENCE" or row["status"] != "ACTIVE":
        return 0
    scope = normalized(row["scope_key"])
    fields = normalized(f"{scope} {row['attribute']}")
    content = normalized(row["content"] or "")
    explicit = _domains(f"{fields} {content}")
    formatting = _has(fields, _FORMAT_FIELDS) or scope in _GLOBAL and _has(content, _FORMS)
    if formatting:
        if "presentation" not in query_domains:
            return 0
        business = explicit - {"presentation"}
        if business and not business & query_domains:
            return 0
        scope_domains = _domains(scope)
        summary_scope = "presentation" in explicit and _has(scope, _TASK_SUMMARY)
        if summary_scope and "schedule" not in query_domains:
            return 0
        if (
            scope not in _GLOBAL
            and not scope_domains & {"schedule", "study"}
            and not summary_scope
            and scope not in _FORMAT_FIELDS
        ):
            # 模型给出的未知 scope 不自动成为全局格式偏好。
            return 0
        return 2 if business and scope not in _GLOBAL else 1
    return 2 if explicit & query_domains else 0


def select_typed_preference(query, active, pinned_ids):
    """只选一条，先比较适用域，再按更新时间和 ID 稳定排序。"""
    domains = _domains(normalized(query))
    ranked = [
        (score, row)
        for row in active
        if row["id"] not in pinned_ids
        if (score := _priority(domains, row))
    ]
    ranked.sort(key=lambda item: item[1]["id"])
    ranked.sort(key=lambda item: (item[0], item[1]["updated_at"]), reverse=True)
    return ranked[0][1] if ranked else None
