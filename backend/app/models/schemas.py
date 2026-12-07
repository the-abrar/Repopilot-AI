"""SQLAlchemy ORM models and Pydantic schemas.

Section A: SQLAlchemy 2.0 ORM models mirroring sql/001_init.sql exactly.
Section B: Pydantic v2 schemas for request/response validation.
"""

from datetime import datetime
from typing import Literal

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    UUID,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, HttpUrl, Field, field_validator
from uuid import UUID as PyUUID

from app.core.config import get_settings


# =============================================================================
# Section A — SQLAlchemy 2.0 ORM models
# =============================================================================


class Base(DeclarativeBase):
    """ORM declarative base."""


class Repository(Base):
    __tablename__ = "repositories"

    id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid4
    )
    owner: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    default_branch: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="main"
    )
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default="pending",
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    chunk_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    architecture_mermaid: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default="now()"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default="now()",
        onupdate=func.now(),
    )

    chunks: Mapped[list["CodeChunk"]] = relationship(
        back_populates="repo",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    reviews: Mapped[list["PRReview"]] = relationship(
        back_populates="repo", cascade="all, delete-orphan", passive_deletes=True
    )

    __table_args__ = (
        UniqueConstraint("owner", "name", name="uq_repositories_owner_name"),
        CheckConstraint(
            status.in_(["pending", "fetching", "parsing", "embedding", "indexed", "failed"]),
            name="chk_repositories_status",
        ),
    )


class CodeChunk(Base):
    __tablename__ = "code_chunks"

    id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid4
    )
    repo_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
    )
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    language: Mapped[str] = mapped_column(Text, nullable=False)
    chunk_type: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="block"
    )
    symbol_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    code_snippet: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(768), nullable=True
    )
    tsv: Mapped[object] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('simple', coalesce(file_path,'') || ' ' || "
            "coalesce(symbol_name,'') || ' ' || code_snippet)",
            persisted=True,
        ),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default="now()"
    )

    repo: Mapped["Repository"] = relationship(back_populates="chunks")

    __table_args__ = (
        CheckConstraint("end_line >= start_line", name="chk_code_chunks_end_line_gte_start_line"),
    )


class PRReview(Base):
    __tablename__ = "pr_reviews"

    id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid4
    )
    repo_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
    )
    pr_number: Mapped[int] = mapped_column(Integer, nullable=False)
    head_sha: Mapped[str] = mapped_column(Text, nullable=False)
    pr_title: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    pr_url: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    review_markdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    github_comment_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default="processing",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default="now()"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default="now()",
        onupdate=func.now(),
    )

    repo: Mapped["Repository"] = relationship(back_populates="reviews")

    __table_args__ = (
        UniqueConstraint(
            "repo_id", "pr_number", "head_sha", name="uq_pr_reviews_repo_pr_sha"
        ),
        CheckConstraint(
            status.in_(["processing", "completed", "failed", "skipped"]),
            name="chk_pr_reviews_status",
        ),
    )


# =============================================================================
# Section B — Pydantic v2 schemas
# =============================================================================


class RepoCreateRequest(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    url: HttpUrl
    github_token: str | None = None
    max_files: int | None = Field(
        default=None,
        ge=1,
        le=get_settings().MAX_FILES_PER_REPO,
        description="Max source files to index (1..MAX_FILES_PER_REPO). Indexes a small slice when set.",
    )


class RepoResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: PyUUID
    owner: str
    name: str
    url: str
    default_branch: str
    status: str
    error_message: str | None = None
    file_count: int
    chunk_count: int
    architecture_mermaid: str | None = None
    created_at: datetime
    updated_at: datetime


class ChunkResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: PyUUID
    repo_id: PyUUID
    file_path: str
    start_line: int
    end_line: int
    language: str
    chunk_type: str
    symbol_name: str | None = None
    code_snippet: str
    created_at: datetime


class IngestionEvent(BaseModel):
    stage: Literal["fetching", "parsing", "embedding", "indexed", "failed"]
    message: str
    progress: float = Field(ge=0.0, le=1.0)
    repo_id: PyUUID


class PRReviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: PyUUID
    repo_id: PyUUID
    pr_number: int
    head_sha: str
    pr_title: str
    pr_url: str
    status: str
    review_markdown: str | None = None
    github_comment_url: str | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime


class HealthResponse(BaseModel):
    status: str
    environment: str
    database: bool
    embedding_dim: int


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatStreamRequest(BaseModel):
    question: str = Field(
        min_length=1, max_length=get_settings().CHAT_MAX_QUESTION_CHARS
    )
    history: list[ChatMessage] = []

    @field_validator("history")
    @classmethod
    def _validate_history_turns(cls, value: list[ChatMessage]) -> list[ChatMessage]:
        if len(value) > get_settings().CHAT_MAX_HISTORY_TURNS:
            raise ValueError(
                f"history exceeds {get_settings().CHAT_MAX_HISTORY_TURNS} turns"
            )
        return value


def parse_github_url(url: str) -> tuple[str, str]:
    """Parse a GitHub repository URL into (owner, repo).

    Handles trailing `.git` and trailing slashes. Raises ValueError for
    non-GitHub URLs.
    """
    cleaned = url.strip().rstrip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]

    prefixes = (
        "https://github.com/",
        "http://github.com/",
        "github.com/",
        "git@github.com:",
    )

    matched = False
    rest = ""
    for prefix in prefixes:
        if cleaned.startswith(prefix):
            matched = True
            rest = cleaned[len(prefix):]
            break

    if not matched:
        raise ValueError(f"Not a GitHub URL: {url!r}")

    # Strip any leading scheme/user@ remnants already handled above.
    parts = rest.split("/")
    if len(parts) < 2:
        raise ValueError(f"Not a GitHub repository URL: {url!r}")

    owner = parts[0]
    repo = parts[1]

    if not owner or not repo:
        raise ValueError(f"Invalid GitHub repository URL: {url!r}")

    return owner, repo
