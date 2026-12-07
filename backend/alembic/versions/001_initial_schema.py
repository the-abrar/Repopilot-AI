"""Initial schema: tsvector + GIN index alongside pgvector embedding.

Ensures pgvector extension, tsvector column with GIN index, and embedding
column with HNSW index exist on code_chunks. Idempotent (IF NOT EXISTS) so it
can be stamped onto an existing database created by sql/001_init.sql.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Enable extensions (idempotent).
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    # Ensure the tsvector column exists on code_chunks. It is defined as
    # GENERATED ALWAYS AS ... STORED in sql/001_init.sql; adding it here is
    # guarded by checking information_schema so the migration is re-runnable.
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'code_chunks' AND column_name = 'tsv'
            ) THEN
                ALTER TABLE code_chunks
                    ADD COLUMN tsv tsvector
                        GENERATED ALWAYS AS (
                            to_tsvector('simple',
                                coalesce(file_path, '') || ' ' ||
                                coalesce(symbol_name, '') || ' ' ||
                                coalesce(code_snippet, '')
                            )
                        ) STORED;
            END IF;
        END $$;
        """
    )

    # GIN index on tsvector column for keyword search.
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_chunks_tsv ON code_chunks USING GIN (tsv)"
    )

    # HNSW index on pgvector embedding column for cosine similarity search.
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_chunks_embedding ON code_chunks "
        "USING hnsw (embedding vector_cosine_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_chunks_embedding")
    op.execute("DROP INDEX IF EXISTS idx_chunks_tsv")
