-- Store ia-hf1020's credit for income above $90,000. Run once, as one
-- transaction: an error leaves the row as it was.
--
-- HF 1020 ends Iowa's $90,000 income limit on the child and dependent care
-- credit: everyone with net income of $25,000 or more gets 50% of the federal
-- credit, from tax year 2025. The model holds the share above $90,000 in fraction[7], which the bill's stored definition leaves out,
-- so its largest change is never applied.
--
-- The write-up pointed its "$90K+" entry at fraction[6], which covers $45,000
-- to $90,000. It now names fraction[7], and the "$40K-$90K" entry names both
-- brackets it describes.
--
-- To undo it: remove fraction[7] from both columns, and give the two write-up
-- entries "parameter" fraction[5] and fraction[6] again.

BEGIN;
SET LOCAL lock_timeout = '10s';

DO $$
BEGIN
  UPDATE public.reform_impacts
  SET reform_params = reform_params || '{
        "gov.states.ia.tax.income.credits.child_care.fraction[7].amount": {"2025-01-01.2100-12-31": 0.5}
      }'::jsonb,
      baseline_params = baseline_params || '{
        "gov.states.ia.tax.income.credits.child_care.fraction[7].amount": {"2025-01-01.2100-12-31": 0}
      }'::jsonb,
      provisions = (
        SELECT jsonb_agg(
          CASE provision.entry ->> 'label'
            WHEN 'CDCC fraction ($40K-$90K income)' THEN (provision.entry - 'parameter') || '{
              "parameters": [
                "gov.states.ia.tax.income.credits.child_care.fraction[5].amount",
                "gov.states.ia.tax.income.credits.child_care.fraction[6].amount"
              ]}'::jsonb
            WHEN 'CDCC fraction ($90K+ income)' THEN provision.entry || '{
              "parameter": "gov.states.ia.tax.income.credits.child_care.fraction[7].amount"
              }'::jsonb
            ELSE provision.entry
          END ORDER BY provision.position)
        FROM jsonb_array_elements(provisions) WITH ORDINALITY AS provision(entry, position))
  WHERE id = 'ia-hf1020'
    -- Only the definition and write-up this migration was written for.
    AND md5(provisions::text) = 'bef7ac531508469e0941f084dd860c54'
    AND reform_params = '{
      "gov.states.ia.tax.income.credits.child_care.fraction[4].amount": {"2025-01-01.2100-12-31": 0.5},
      "gov.states.ia.tax.income.credits.child_care.fraction[5].amount": {"2025-01-01.2100-12-31": 0.5},
      "gov.states.ia.tax.income.credits.child_care.fraction[6].amount": {"2025-01-01.2100-12-31": 0.5}
    }'::jsonb;

  IF NOT FOUND AND EXISTS (SELECT FROM public.reform_impacts WHERE id = 'ia-hf1020') THEN
    RAISE EXCEPTION 'ia-hf1020 has changed since this migration was written: check its definition first';
  END IF;
END $$;

COMMIT;
