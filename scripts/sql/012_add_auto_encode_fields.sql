-- Automatic encoding (p452): what happened when a bill in the
-- encode-automatically band (triage_core.triage_band) was sent to a headless
-- /encode-bill run. Safe to run more than once; apply after 011. The
-- auto-encode workflow refuses to encode without these columns, so a failing
-- bill can't be retried every day.

ALTER TABLE processed_bills
    ADD COLUMN IF NOT EXISTS auto_encode_status TEXT,          -- queued | pr_opened | structural | not_modelable | failed
    ADD COLUMN IF NOT EXISTS auto_encode_attempts INTEGER DEFAULT 0,
    ADD COLUMN IF NOT EXISTS auto_encode_attempted_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS auto_encode_run_url TEXT,         -- the GitHub Actions run
    ADD COLUMN IF NOT EXISTS auto_encode_pr_url TEXT;          -- the review PR it opened
