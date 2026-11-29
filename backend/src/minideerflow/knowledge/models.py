"""文档来源与索引状态的持久化边界。"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from minideerflow.workspace.models import WorkspaceError

DOCUMENT_MIMES = frozenset({"application/pdf", "text/markdown", "text/plain"})
IndexStatus = Literal["PARSING", "PARSED", "EMBEDDING", "READY", "FAILED"]


class KnowledgeError(WorkspaceError):
    """沿用 Workspace 的脱敏 HTTP 错误格式。"""


@dataclass(frozen=True)
class SourceBlock:
    text: str
    source_ref: str
    section: str | None = None
    page_numbers: tuple[int, ...] | None = None
    offset: int = 0
    first_line: int | None = None


@dataclass(frozen=True)
class ParsedDocument:
    blocks: tuple[SourceBlock, ...]
    parser_version: str


class ChunkRecord(BaseModel):
    id: str
    document_id: str
    version_id: str
    ordinal: int
    source_text: str
    section: str | None
    page_numbers: tuple[int, ...] | None
    source_ref: str
    source_offsets: tuple[int, int]
    line_range: tuple[int, int] | None


class IndexVersion(BaseModel):
    id: str
    status: IndexStatus
    parser_version: str | None
    chunker_version: str
    embedding_profile: str | None
    chunk_count: int
    error_code: str | None
    created_at: str
    finished_at: str | None


class DocumentRecord(BaseModel):
    id: str
    thread_id: str
    file_id: str
    filename: str
    content_sha256: str
    active_version_id: str | None
    active: IndexVersion | None = None
    requires_rebuild: bool = False
    latest: IndexVersion


class VectorHit(BaseModel):
    chunk_id: str
    distance: float


class KnowledgeHit(BaseModel):
    evidence_id: str | None = None
    rerank_score: float | None = None
    chunk: ChunkRecord
    filename: str
    distance: float


class KnowledgeStatus(BaseModel):
    enabled: bool
    configured: bool
    available: bool
    model: str | None
    error_code: str | None = None
    rerank_model: str | None = None
    rerank_available: bool = False


class KnowledgeEvidence(BaseModel):
    id: str
    run_id: str
    thread_id: str
    filename: str
    file_id: str
    distance: float
    retrieved_at: str
    chunk: ChunkRecord
    cited: bool = False


class KnowledgeReferences(BaseModel):
    evidence: list[KnowledgeEvidence]
    invalid_reference_count: int = 0
