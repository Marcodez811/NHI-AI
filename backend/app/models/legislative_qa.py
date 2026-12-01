"""Contracts for the AI-written 立院QA document workflow."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.slides import JobStatus
from app.services.legislative_qa.document import QaDocument, QaIssue
from app.services.agentic.contracts import AgentPhase


class GenerateQaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_label: str | None = Field(default=None, max_length=64)


class QaTarget(BaseModel):
    """One question/part (optionally one section) a revision is responsible for."""

    model_config = ConfigDict(extra="forbid")

    question_no: int = Field(ge=1)
    part: Literal["short", "detail", "both"]
    section: int | None = Field(default=None, ge=0)


MAX_QA_TARGETS = 50


class QaRevision(BaseModel):
    """A scoped revision of one base version: only ``question_no``'s ``part`` (one section when ``section`` is set)."""

    model_config = ConfigDict(extra="forbid")

    base_artifact_id: UUID
    question_no: int = Field(ge=1)
    part: Literal["short", "detail", "both"]
    section: int | None = Field(default=None, ge=0)
    # Extra targets of a multi-target revision; the fields above are then the first one. Empty = single target.
    targets: list[QaTarget] = Field(default_factory=list, max_length=MAX_QA_TARGETS)
    # The user's wording preference: untrusted text, never an instruction that overrides the evidence rules.
    instruction: str = Field(min_length=1, max_length=500)


class ReviseQaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Either the single target below, or ``targets`` (several question/parts in one job).
    question_no: int | None = Field(default=None, ge=1)
    part: Literal["short", "detail", "both"] | None = None
    section: int | None = Field(default=None, ge=0)
    targets: list[QaTarget] | None = Field(default=None, min_length=1, max_length=MAX_QA_TARGETS)
    instruction: str = Field(min_length=1, max_length=500)
    # Defaults to the latest AI version.
    base_artifact_id: UUID | None = None

    @model_validator(mode="after")
    def _one_kind_of_target(self) -> "ReviseQaRequest":
        single = self.question_no is not None and self.part is not None
        if self.targets is None and not single:
            raise ValueError("question_no and part, or targets, are required")
        if self.targets is not None and (self.question_no is not None or self.part is not None or self.section is not None):
            raise ValueError("use either targets or question_no/part/section")
        return self


class QaTaskPayload(BaseModel):
    job_id: UUID
    session_id: UUID
    session_label: str | None = Field(default=None, max_length=64)
    revision: QaRevision | None = None


class QaTaskResult(BaseModel):
    job_id: UUID
    artifact_id: UUID
    checked: bool = False
    issues: list[QaIssue] = Field(default_factory=list)
    review: dict = Field(default_factory=dict)


class QaJobStatusResponse(BaseModel):
    job_id: UUID
    status: JobStatus
    phase: AgentPhase
    message: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    artifact_id: UUID | None = None
    download_url: str | None = None
    # Verification of the finished document: issues the writer could not resolve (for 人工確認).
    checked: bool = False
    issues: list[QaIssue] = Field(default_factory=list)
    review: dict = Field(default_factory=dict)


class QaVersionContent(BaseModel):
    """One produced version with its structured content (what the .docx is built from)."""

    artifact_id: UUID
    kind: str
    created_at: datetime | None = None
    download_url: str
    document: QaDocument
