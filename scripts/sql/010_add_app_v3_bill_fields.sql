-- Fields App v3 reads for a 2027 bill report, written by the bill pipeline
-- (docs/APP_V3_BILL_CONTRACT.md). Safe to run more than once. Apply after
-- 009_add_bill_intake_metadata.sql.

-- research: one row per bill analysis. App v3 reads research with select=*,
-- so these reach its bill feed without a code change there.
ALTER TABLE research
    ADD COLUMN IF NOT EXISTS session_name TEXT,              -- OpenStates session identifier, as in processed_bills
    ADD COLUMN IF NOT EXISTS session_year INTEGER,           -- first calendar year of the session (2027 for 2027-2028)
    ADD COLUMN IF NOT EXISTS sponsors JSONB,                 -- copied from processed_bills at encoding
    ADD COLUMN IF NOT EXISTS introduced_date DATE,           -- copied from processed_bills at encoding
    ADD COLUMN IF NOT EXISTS bill_text_url TEXT,             -- copied from processed_bills at encoding
    ADD COLUMN IF NOT EXISTS app_report_id TEXT,             -- App v3 saved report UUID (/v2/user-reports)
    ADD COLUMN IF NOT EXISTS app_report_url TEXT,            -- https://policyengine.org/us/report/<uuid>
    ADD COLUMN IF NOT EXISTS review_pr_url TEXT,             -- the bill-review PR that approved it
    ADD COLUMN IF NOT EXISTS approved_at TIMESTAMPTZ;        -- set by publish-bill.yml when the PR merges

CREATE INDEX IF NOT EXISTS idx_research_session_year ON research (session_year);

-- validation_metadata: the comparison step's output, one row per research id.
ALTER TABLE validation_metadata
    ADD COLUMN IF NOT EXISTS comparisons JSONB,              -- array of comparison rows (contract section 3)
    ADD COLUMN IF NOT EXISTS calibration_check JSONB;        -- scripts/readiness_lookup.py output for the bill
