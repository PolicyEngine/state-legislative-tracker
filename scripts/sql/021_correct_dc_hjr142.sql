-- Store dc-hjr142's repeal of the DC child tax credit. Run once, as one
-- transaction: an error leaves the row as it was.
--
-- The write-up says the resolution ends DC's $1,000 child tax credit from tax
-- year 2026, but the stored definition holds only the earned income tax credit
-- change, so the credit was never removed.
--
-- The stored 85% match also ran to 2100. The law the resolution restores gives
-- 85% for 2025 to 2028 and 100% from 2029, so the match now ends in 2028.
--
-- The write-up stays as it is. The resolution also undoes other parts of the
-- act, such as DC's own standard deduction, which neither the write-up nor the
-- stored definition covers.
--
-- To undo it: remove gov.states.dc.tax.income.credits.ctc.amount from both
-- columns, and end the match's period in 2100 again.

BEGIN;
SET LOCAL lock_timeout = '10s';

DO $$
BEGIN
  UPDATE public.reform_impacts
  SET reform_params = reform_params || '{
        "gov.states.dc.tax.income.credits.eitc.with_children.match": {"2025-01-01.2028-12-31": 0.85},
        "gov.states.dc.tax.income.credits.ctc.amount": {"2026-01-01.2100-12-31": 0}
      }'::jsonb,
      baseline_params = baseline_params || '{
        "gov.states.dc.tax.income.credits.eitc.with_children.match": {"2025-01-01.2028-12-31": 1},
        "gov.states.dc.tax.income.credits.ctc.amount": {"2026-01-01.2100-12-31": 1000}
      }'::jsonb
  WHERE id = 'dc-hjr142'
    -- Only the definition this migration was written for.
    AND reform_params = '{
      "gov.states.dc.tax.income.credits.eitc.with_children.match": {"2025-01-01.2100-12-31": 0.85}
    }'::jsonb;

  IF NOT FOUND AND EXISTS (SELECT FROM public.reform_impacts WHERE id = 'dc-hjr142') THEN
    RAISE EXCEPTION 'dc-hjr142 has changed since this migration was written: check its definition first';
  END IF;
END $$;

COMMIT;
