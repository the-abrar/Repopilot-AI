-- RepoPilot AI Phase 1 schema (source of truth; also runs on Supabase SQL editor)
-- NOTE: if EMBEDDING_DIM in app/core/config.py changes, the vector(768) size
-- below must change to match.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS repositories (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  owner         TEXT NOT NULL,
  name          TEXT NOT NULL,
  url           TEXT NOT NULL,
  default_branch TEXT NOT NULL DEFAULT 'main',
  status        TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','fetching','parsing','embedding','indexed','failed')),
  error_message TEXT,
  file_count    INTEGER NOT NULL DEFAULT 0,
  chunk_count   INTEGER NOT NULL DEFAULT 0,
  architecture_mermaid TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (owner, name)
);

CREATE TABLE IF NOT EXISTS code_chunks (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  repo_id     UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
  file_path   TEXT NOT NULL,
  start_line  INTEGER NOT NULL,
  end_line    INTEGER NOT NULL,
  language    TEXT NOT NULL,
  chunk_type  TEXT NOT NULL DEFAULT 'block',   -- function | class | method | block
  symbol_name TEXT,
  code_snippet TEXT NOT NULL,
  embedding   vector(768),
  tsv         tsvector GENERATED ALWAYS AS (
                to_tsvector('simple', coalesce(file_path,'') || ' ' || coalesce(symbol_name,'') || ' ' || code_snippet)
              ) STORED,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (end_line >= start_line)
);

CREATE INDEX IF NOT EXISTS idx_chunks_repo ON code_chunks (repo_id);
CREATE INDEX IF NOT EXISTS idx_chunks_repo_file ON code_chunks (repo_id, file_path);
CREATE INDEX IF NOT EXISTS idx_chunks_tsv ON code_chunks USING GIN (tsv);
CREATE INDEX IF NOT EXISTS idx_chunks_embedding ON code_chunks
  USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS pr_reviews (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  repo_id     UUID REFERENCES repositories(id) ON DELETE SET NULL,
  pr_number   INTEGER NOT NULL,
  head_sha    TEXT,
  review_body TEXT,
  status      TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','posted','failed')),
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_repositories_updated_at ON repositories;
CREATE TRIGGER trg_repositories_updated_at
BEFORE UPDATE ON repositories
FOR EACH ROW
EXECUTE FUNCTION set_updated_at();
