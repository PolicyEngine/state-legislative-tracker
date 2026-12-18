-- Start ny-s9077 in 2027. Run once, as one transaction: an error leaves the row
-- as it was.
--
-- S 9077 changes nothing before 2027: $1,150 and $750 in 2027, rising to $1,500
-- for every child under 18 in 2030. The row stores two values from 2025 that are
-- already current law in 2025 to 2027, so app v3 opens the bill in 2026, where
-- it changes nothing. They now start in 2028, the first year current law turns
-- them off, and the earliest stored year is 2027.
--
-- The amounts for each child, the age limit and the write-up stay as they are.
-- The $1,500 stays the same after 2030, though the bill indexes it from 2031.
--
-- To undo it: give both values their 2025-01-01.2100-12-31 period again, true
-- and 1000 in both columns.

BEGIN;
SET LOCAL lock_timeout = '10s';

DO $$
BEGIN
  UPDATE public.reform_impacts
  SET reform_params = reform_params || '{
        "gov.states.ny.tax.income.credits.ctc.post_2024.in_effect": {"2028-01-01.2100-12-31": true},
        "gov.states.ny.tax.income.credits.ctc.post_2024.phase_out.increment": {"2028-01-01.2100-12-31": 1000}
      }'::jsonb,
      baseline_params = baseline_params || '{
        "gov.states.ny.tax.income.credits.ctc.post_2024.in_effect": {"2028-01-01.2100-12-31": false},
        "gov.states.ny.tax.income.credits.ctc.post_2024.phase_out.increment": {"2028-01-01.2100-12-31": 1}
      }'::jsonb
  WHERE id = 'ny-s9077'
    -- Only the definition this migration was written for.
    AND reform_params = '{
      "gov.states.ny.tax.income.credits.ctc.post_2024.amount[0].amount": {"2027-01-01.2027-12-31": 1150, "2028-01-01.2028-12-31": 1300, "2029-01-01.2100-12-31": 1500},
      "gov.states.ny.tax.income.credits.ctc.post_2024.amount[1].amount": {"2027-01-01.2027-12-31": 750, "2028-01-01.2028-12-31": 1000, "2029-01-01.2029-12-31": 1250, "2030-01-01.2100-12-31": 1500},
      "gov.states.ny.tax.income.credits.ctc.post_2024.amount[2].threshold": {"2027-01-01.2100-12-31": 18},
      "gov.states.ny.tax.income.credits.ctc.post_2024.in_effect": {"2025-01-01.2100-12-31": true},
      "gov.states.ny.tax.income.credits.ctc.post_2024.phase_out.increment": {"2025-01-01.2100-12-31": 1000}
    }'::jsonb;

  IF NOT FOUND AND EXISTS (SELECT FROM public.reform_impacts WHERE id = 'ny-s9077') THEN
    RAISE EXCEPTION 'ny-s9077 has changed since this migration was written: check its definition first';
  END IF;
END $$;

COMMIT;
