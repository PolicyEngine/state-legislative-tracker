-- Bill intake metadata for the 2027 sessions, written by
-- scripts/openstates_monitor.py and read by App v3's bill overview
-- (what the bill does, who introduced it, when, and a link to its text).
-- Safe to run more than once. Until it runs, the monitor saves bills
-- without these columns and prints a warning.

ALTER TABLE processed_bills
    ADD COLUMN IF NOT EXISTS sponsors JSONB,                 -- [{name, primary, classification, entity_type, party, district, chamber}], primary first
    ADD COLUMN IF NOT EXISTS introduced_date DATE,           -- OpenStates first_action_date
    ADD COLUMN IF NOT EXISTS bill_text_url TEXT,             -- latest version's PDF or HTML, else the first source page
    ADD COLUMN IF NOT EXISTS session_start_date DATE,        -- from OpenStates legislative_sessions
    ADD COLUMN IF NOT EXISTS session_end_date DATE,
    ADD COLUMN IF NOT EXISTS session_classification TEXT;    -- "primary" or "special"

CREATE INDEX IF NOT EXISTS idx_processed_bills_introduced_date
    ON processed_bills (introduced_date);
