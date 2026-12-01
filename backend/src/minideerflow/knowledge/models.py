"""文档来源与索引状态的持久化边界。"""

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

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


class RetrievalScores(BaseModel):
    distance: float | None = None
    dense_rank: int | None = None
    lexical_rank: int | None = None
    lexical_score: float | None = None
    lexical_method: str | None = None
    rrf_score: float | None = None
    rerank_score: float | None = None
    retrieval_mode: str | None = None


class RetrievalCandidate(RetrievalScores):
    chunk_id: str


class KnowledgeHit(RetrievalScores):
    source_thread_id: str | None = None
    base_id: str | None = None
    base_name: str | None = None
    evidence_id: str | None = None
    chunk: ChunkRecord
    filename: str


class KnowledgeStatus(BaseModel):
    enabled: bool
    configured: bool
    available: bool
    model: str | None
    error_code: str | None = None
    rerank_model: str | None = None
    rerank_available: bool = False
    lexical_status: str = "unavailable"
    retrieval_mode: str = "dense"


class RetrievalDiagnostics(BaseModel):
    mode: str = "empty"
    dense_candidates: int = 0
    lexical_candidates: int = 0
    fused_candidates: int = 0
    reranked: bool = False
    degraded_reasons: list[str] = Field(default_factory=list)
    elapsed_ms: dict[str, float] = Field(default_factory=dict)


class SearchResult(BaseModel):
    hits: list[KnowledgeHit] = Field(default_factory=list)
    diagnostics: RetrievalDiagnostics = Field(default_factory=RetrievalDiagnostics)
    candidate_ids: list[str] = Field(default_factory=list)
    cache_hit: bool = False


class KnowledgeEvidence(RetrievalScores):
    source_thread_id: str | None = None
    base_id: str | None = None
    base_name: str | None = None
    id: str
    run_id: str
    thread_id: str
    filename: str
    file_id: str
    retrieved_at: str
    chunk: ChunkRecord
    cited: bool = False


class KnowledgeReferences(BaseModel):
    evidence: list[KnowledgeEvidence]
    invalid_reference_count: int = 0
    citation_gap_candidate: bool = False


@dataclass(frozen=True)
class ScopedDocument:
    document_id: str
    source_thread_id: str
    filename: str
    active_version_id: str | None
    embedding_profile: str | None
    base_id: str | None = None
    base_name: str | None = None


AssessmentText = Annotated[str, Field(min_length=1, max_length=240)]


class Assessment(BaseModel):
    """模型只能评估给定来源的支持度。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    verdict: Literal["SUFFICIENT", "PARTIAL", "INSUFFICIENT", "CONFLICTING"]
    supported_ids: list[str] = Field(max_length=8)
    missing_points: list[AssessmentText] = Field(max_length=5)
    suggested_queries: list[AssessmentText] = Field(max_length=3)

    @model_validator(mode="after")
    def check_result(self):
        if len(set(self.supported_ids)) != len(self.supported_ids):
            raise ValueError("Duplicate evidence IDs")
        if self.verdict == "SUFFICIENT" and (not self.supported_ids or self.missing_points):
            raise ValueError("Invalid sufficiency assessment")
        return self


KNOWLEDGE_READ_TOOLS = ("search_knowledge", "list_knowledge_documents", "assess_knowledge_evidence")
