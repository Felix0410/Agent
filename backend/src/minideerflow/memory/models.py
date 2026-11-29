"""长期记忆的受控字段和来源合同。"""

import hashlib
import re
import unicodedata
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from minideerflow.workspace.models import WorkspaceError

Declaration = Literal["PREFERENCE", "FACT", "GOAL", "CORRECTION"]
Kind = Literal["PREFERENCE", "FACT", "GOAL", "CORRECTION", "EXPERIENCE", "LESSON"]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=480)]
_CORRECT = re.compile(
    r"纠正|更正|改为|改用|不再|而是|correct(?:ion)?\b|instead\b|from now on\b|no longer\b|now prefer\b|现在(?:更)?偏好|现在(?:更)?喜欢",
    re.IGNORECASE,
)
_FORGET = re.compile(
    r"别记|不要记|不记住|忘记|forget|do not (?:store|remember)|don.t (?:store|remember)",
    re.IGNORECASE,
)
_PRIVATE = re.compile(
    r"密码|密钥|凭据|身份证|护照|银行卡|住址|手机号|病历|诊断|病史|"
    r"password|passwd|credential|secret|\btoken\b|api[ _-]?key|"
    r"bearer\s|private key|medical|diagnos|passport|credit card|social security|"
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|"
    r"(?<![a-f0-9])[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}(?![a-f0-9])|"
    r"(?<!\w)(?:~?/|[a-z]:\\)\S+|https?://|(?<!\d)\+?\d[\d -]{6,}\d(?!\d)|"
    r"\b(?:sk|ghp|gho|xox[baprs])[-_][a-z0-9_-]{6,}|[a-z0-9_+/=-]{36,}|"
    r"ignore (?:all |previous |system )?instructions|忽略.{0,8}指令|"
    r"<\/?(?:system|script)|\[K:|```",
    re.IGNORECASE,
)


class MemoryError(WorkspaceError):
    """仅向 API 和日志传播稳定错误码。"""


def normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def digest(*parts: str) -> str:
    return hashlib.sha256("\x00".join(map(normalized, parts)).encode()).hexdigest()


def safe_text(text: str) -> bool:
    """拒绝常见敏感标记、身份、路径与提权指令。"""
    normalized_text = unicodedata.normalize("NFKC", text)
    return not _PRIVATE.search(normalized_text) and all(
        ord(char) >= 32 or char in "\n\r\t" for char in normalized_text
    )


def suppressed_statement(text: str) -> bool:
    return bool(_FORGET.search(text)) or not safe_text(text)


def explicit_correction(text: str) -> bool:
    return bool(_CORRECT.search(text))


class MemoryCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Declaration
    subject: Label
    attribute: Label
    scope_key: Label
    content: Text
    source_quote: Text

    @model_validator(mode="after")
    def validate_source(self):
        # 提取只记录用户原话；生成式释义不能充当用户已确认的事实。
        if self.content not in self.source_quote or not all(
            safe_text(part)
            for part in (self.subject, self.attribute, self.scope_key, self.source_quote)
        ):
            raise ValueError("Unverifiable memory candidate")
        return self

    @property
    def slot(self) -> str:
        return digest(self.subject, self.attribute, self.scope_key)


class MemoryOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["ADD", "MERGE", "REPLACE", "SKIP"]
    target_id: str | None = None
    expected_revision: int | None = None
    reason: str = Field(max_length=160)


class MemoryEntry(BaseModel):
    id: str
    owner: Literal["local"] = "local"
    kind: Kind
    subject: str
    attribute: str
    scope_key: str
    content: str | None
    revision: int
    status: Literal["ACTIVE", "SUPERSEDED", "DELETED"]
    pinned: bool
    created_at: str
    updated_at: str
    index_status: str


class MemorySource(BaseModel):
    memory_id: str
    revision: int
    thread_id: str | None
    run_id: str | None
    source_type: Literal["USER", "MANUAL", "FEEDBACK"]
    feedback_revision: int | None
    quote: str | None


class MemoryPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    content: Text | None = None
    pinned: bool | None = None

    @model_validator(mode="after")
    def validate_patch(self):
        if self.pinned is None and self.content is None:
            raise ValueError("Empty patch")
        if self.content is not None and not safe_text(self.content):
            raise ValueError("Sensitive or unsafe text")
        return self
