"""历史工具仅检索逐会话授权的用户原话。"""

import sqlite3
from typing import Annotated

from langchain.tools import ToolRuntime, tool
from pydantic import Field

from minideerflow.personal.history import encode
from minideerflow.personal.models import PersonalError
from minideerflow.tools.personal_tools import personal_context, reply_error
from minideerflow.tools.registry import ToolDefinition
from minideerflow.workspace.models import WorkspaceContext

Keyword = Annotated[str, Field(min_length=1, max_length=80)]


@tool
async def search_history(
    query: Annotated[str, Field(min_length=1, max_length=400)],
    runtime: ToolRuntime[WorkspaceContext],
    keywords: Annotated[list[Keyword] | None, Field(max_length=20)] = None,
    thread_id: Annotated[str | None, Field(max_length=36)] = None,
    from_date: Annotated[str | None, Field(max_length=10)] = None,
    to_date: Annotated[str | None, Field(max_length=10)] = None,
    top_k: Annotated[int, Field(ge=1, le=5)] = 5,
) -> str:
    """Search allowed past user statements using short, distinctive literal keywords. Use relevant hits and cite only their [H:UUID] IDs. Partial and incomplete outcomes mean coverage is limited; an error means the lookup failed. A later empty lookup does not supersede earlier hits. Optional YYYY-MM-DD bounds use the user's timezone."""
    try:
        context, identity = await personal_context(runtime, "search_history", "read")
        result = await context.personal_service.history.search(
            identity, query, keywords or [], thread_id, from_date, to_date, top_k
        )
        return encode(result)
    except PersonalError as exc:
        return reply_error(exc)
    except sqlite3.Error:
        return "ERROR[PERSONAL_HISTORY_SEARCH_FAILED]: History lookup failed; existing evidence remains usable."


def register_history_tool(registry, enabled):
    if enabled:
        registry.register(
            ToolDefinition(
                search_history.name,
                search_history,
                "builtin",
                "read",
                6,
                "personal",
                search_history.description,
            )
        )
