-- Triage v2 (scripts/triage_core.py): the priority score and what each
-- score was based on. Safe to run more than once; apply after 009. Until it
-- runs, triage saves only the v1 columns (confidence_score, reform_type,
-- scoring_reasoning) and prints a warning.

ALTER TABLE processed_bills
    ADD COLUMN IF NOT EXISTS priority_score INTEGER,           -- 0-100: breadth, fiscal size, stage, sponsors
    ADD COLUMN IF NOT EXISTS priority_signals JSONB,           -- the inputs behind priority_score
    ADD COLUMN IF NOT EXISTS candidate_parameters JSONB,       -- policyengine-us parameter paths the bill would change
    ADD COLUMN IF NOT EXISTS triage_version TEXT,              -- e.g. "v2-2026-12"
    ADD COLUMN IF NOT EXISTS triage_model TEXT,                -- e.g. "claude-sonnet-5-5"
    ADD COLUMN IF NOT EXISTS triage_text_source TEXT,          -- "bill_text" or "summary"
    ADD COLUMN IF NOT EXISTS triage_text_truncated BOOLEAN,    -- the model read an excerpt
    ADD COLUMN IF NOT EXISTS bill_text_sha256 TEXT,            -- the text it read; a change triggers re-triage
    ADD COLUMN IF NOT EXISTS triaged_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_processed_bills_priority
    ON processed_bills (priority_score DESC);
