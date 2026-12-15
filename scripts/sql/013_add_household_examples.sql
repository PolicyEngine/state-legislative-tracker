-- Household examples for a bill's App v3 report (docs/APP_V3_BILL_CONTRACT.md,
-- section 5): normally three example households, computed under current law
-- and under the bill through the Public API App v3 uses. Written by
-- scripts/household_examples.py --write from /encode-bill. Null means none
-- yet. Safe to run more than once.
--
-- The number may change at merge: tracker PR #229 also wants 013, so
-- whichever merges second takes the next free number (and the script's
-- MIGRATION constant and the contract doc follow it).

ALTER TABLE reform_impacts
    ADD COLUMN IF NOT EXISTS household_examples JSONB;   -- {year, computed_at, model_version, via, examples[]}

COMMENT ON COLUMN reform_impacts.household_examples IS
    'Example households under current law and the bill, via the Public API; shape in docs/APP_V3_BILL_CONTRACT.md section 5';
