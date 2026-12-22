-- Start ny-s9077 in 2027, and take away its income limit from 2027. Run once,
-- as one transaction: an error leaves the row as it was.
--
-- S 9077 changes nothing before 2027: $1,150 and $750 in 2027, rising to $1,500
-- for every child under 18 in 2030. The row stores two values from 2025 that are
-- already current law in 2025 to 2027, so app v3 opens the bill in 2026, where
-- it changes nothing. They now start in 2028, the first year current law turns
-- them off, and the earliest stored year is 2027.
--
-- The bill also has no income limit from 2027. Page 3, lines 1 to 10, reduces
-- only the credits allowable under subparagraphs (A) and (B), the 2025 and 2026
-- credits, and the bill's new amounts are in (B-1) to (B-4). Current law still
-- reduces the credit for income above its thresholds in 2027, so the phase-out
-- rate is now 0 from 2027, and the write-up gains an entry for it that cites
-- those lines.
--
-- The amounts for each child, the age limit and the write-up's four entries
-- stay as they are. The $1,500 stays the same after 2030, though the bill
-- indexes it from 2031.
--
-- To undo it: give in_effect and phase_out.increment their
-- 2025-01-01.2100-12-31 period again, true and 1000 in both columns; remove
-- phase_out.rate from both columns; and remove the write-up's last entry,
-- "Income Limit".

BEGIN;
SET LOCAL lock_timeout = '10s';

DO $$
BEGIN
  UPDATE public.reform_impacts
  SET reform_params = reform_params || '{
        "gov.states.ny.tax.income.credits.ctc.post_2024.in_effect": {"2028-01-01.2100-12-31": true},
        "gov.states.ny.tax.income.credits.ctc.post_2024.phase_out.increment": {"2028-01-01.2100-12-31": 1000},
        "gov.states.ny.tax.income.credits.ctc.post_2024.phase_out.rate": {"2027-01-01.2027-12-31": 0, "2028-01-01.2100-12-31": 0}
      }'::jsonb,
      baseline_params = baseline_params || '{
        "gov.states.ny.tax.income.credits.ctc.post_2024.in_effect": {"2028-01-01.2100-12-31": false},
        "gov.states.ny.tax.income.credits.ctc.post_2024.phase_out.increment": {"2028-01-01.2100-12-31": 1},
        "gov.states.ny.tax.income.credits.ctc.post_2024.phase_out.rate": {"2027-01-01.2027-12-31": 16.5, "2028-01-01.2100-12-31": 0}
      }'::jsonb,
      provisions = provisions || '[{
        "label": "Income Limit",
        "baseline": "$16.50 less per $1,000 of income above $110,000 joint, $55,000 separate, $75,000 others (2027)",
        "reform": "None from 2027",
        "explanation": "The bill''s reduction for income above the thresholds applies only to the credits allowable under subparagraphs (A) and (B), the 2025 and 2026 credits (S 9077, page 3, lines 1 to 10). Its new amounts from 2027, in subparagraphs (B-1) to (B-4), have no income limit."
        }]'::jsonb
  WHERE id = 'ny-s9077'
    -- Only the definition and write-up this migration was written for.
    AND md5(provisions::text) = '6c84c8a1dab9372235dc61aa4dee0b8f'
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
