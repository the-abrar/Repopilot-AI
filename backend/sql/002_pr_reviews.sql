-- RepoPilot AI Phase 5 schema: automated PR reviews.
-- Run on startup via app/core/database.py init_db() (CREATE TABLE IF NOT EXISTS,
-- safe to re-run; no manual SQL steps required).

CREATE TABLE IF NOT EXISTS pr_reviews (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  repo_id       UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
  pr_number     INTEGER NOT NULL,
  head_sha      TEXT NOT NULL,
  pr_title      TEXT NOT NULL DEFAULT '',
  pr_url        TEXT NOT NULL DEFAULT '',
  status        TEXT NOT NULL DEFAULT 'processing'
                CHECK (status IN ('processing', 'completed', 'failed', 'skipped')),
  review_markdown TEXT,
  github_comment_url TEXT,
  error_message   TEXT,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Fix stale Phase-1 constraint if present, then enforce valid statuses.
ALTER TABLE pr_reviews DROP CONSTRAINT IF EXISTS pr_reviews_status_check;
ALTER TABLE pr_reviews ADD CONSTRAINT pr_reviews_status_check
  CHECK (status IN ('processing', 'completed', 'failed', 'skipped'));

CREATE UNIQUE INDEX IF NOT EXISTS idx_pr_reviews_repo_pr_sha
  ON pr_reviews (repo_id, pr_number, head_sha);

-- Backfill columns if the older Phase-1 stub table (pr_reviews with review_body)
-- already exists from sql/001_init.sql.
ALTER TABLE pr_reviews ADD COLUMN IF NOT EXISTS pr_title TEXT NOT NULL DEFAULT '';
ALTER TABLE pr_reviews ADD COLUMN IF NOT EXISTS pr_url TEXT NOT NULL DEFAULT '';
ALTER TABLE pr_reviews ADD COLUMN IF NOT EXISTS review_markdown TEXT;
ALTER TABLE pr_reviews ADD COLUMN IF NOT EXISTS github_comment_url TEXT;
ALTER TABLE pr_reviews ADD COLUMN IF NOT EXISTS error_message TEXT;
ALTER TABLE pr_reviews ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
