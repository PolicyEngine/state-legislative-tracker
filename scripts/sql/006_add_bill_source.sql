-- ============================================================================
-- Add source tracking to processed_bills
-- Supports multiple bill discovery sources (LegiScan, OpenStates, etc.)
-- ============================================================================

ALTER TABLE processed_bills
  ADD COLUMN IF NOT EXISTS source     TEXT DEFAULT 'legiscan',
  ADD COLUMN IF NOT EXISTS source_id  TEXT;

COMMENT ON COLUMN processed_bills.source IS 'Discovery source: legiscan, openstates';
COMMENT ON COLUMN processed_bills.source_id IS 'Original ID from the source (e.g., OpenStates ocd-bill/...)';

-- Unique constraint to prevent cross-source duplicates within a session.
-- Bill numbers repeat across sessions (the 2027 HB 1 is not the 2026 HB 1), so
-- the index includes session_name; on (state, bill_number) alone it would
-- reject every 2027 bill whose number exists in 2026. It catches only rows
-- whose number and session label match exactly ("HB 1" and "HB1", or
-- "2025-2026 Regular Session" and "2026", differ); scripts/bill_identity.py
-- dedups the rest. NULL session labels never conflict, but empty strings do.
-- Delete exact duplicate rows first, or creating the index fails.
CREATE UNIQUE INDEX IF NOT EXISTS idx_processed_bills_state_bill
  ON processed_bills (state, bill_number, session_name);
