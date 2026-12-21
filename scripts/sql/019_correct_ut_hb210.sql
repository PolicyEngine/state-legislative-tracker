-- Correct ut-hb210's marriage credit and child tax credit. Run once, as one
-- transaction: an error leaves the row as it was.
--
-- The row holds the bill's second substitute (2 February 2026).
--
-- Marriage credit: the row turns on gov.contrib.states.ut.hb210.in_effect,
-- which is the credit in the bill's first two versions. policyengine-us holds
-- the second substitute's credit ($158 joint and $79 separate, with income limits
-- of $90,000 and $45,000) behind its own switch, s2_marriage_credit.in_effect.
-- This stores that one.
--
-- Child tax credit: the bill starts the phase-out for single and
-- head-of-household filers at $27,000, half the joint start in force when it
-- was written. HB 290 (2026) is now law and sets $49,000 for them and $61,000
-- for joint filers. Section 4 of its first substitute, written while both bills
-- were open, says that if both passed its amendments to 59-10-1047 would
-- supersede HB 210's. So this leaves the bill's change out: its two names go,
-- and its write-up entry now says the change isn't scored and why. HB 290 was
-- enacted without that section, so leaving the change out is a choice and not
-- something enacted law says.
--
-- "_use_reform" and "_skip_params" go too: the first names the built-in reform
-- compute_impacts.py ran for this bill, and score_via_api.py refuses a row that
-- has it. The switch above replaces it in both scripts.
--
-- Taxpayer credit: the bill gives heads of household the single filer's
-- phase-out start. The row had policyengine-us 2.2.3's estimates for 2026. Utah
-- has since set the real amounts, $28,045 for heads of household and $18,696 for
-- single filers, and newer model versions have them. The row and its write-up
-- now use those. Both are indexed each year; the row keeps 2026's.
--
-- To undo it: put back the values removed or changed below and the write-up entry,
-- which the pull request quotes, and the old switch.

BEGIN;
SET LOCAL lock_timeout = '10s';

DO $$
BEGIN
  UPDATE public.reform_impacts
  SET reform_params = (reform_params - ARRAY[
        '_skip_params',
        '_use_reform',
        'gov.contrib.states.ut.hb210.in_effect',
        'gov.states.ut.tax.income.credits.ctc.reduction.start.HEAD_OF_HOUSEHOLD',
        'gov.states.ut.tax.income.credits.ctc.reduction.start.SINGLE'
      ]) || '{
        "gov.contrib.states.ut.hb210.s2_marriage_credit.in_effect": {"2026-01-01.2100-12-31": true},
        "gov.states.ut.tax.income.credits.taxpayer.phase_out.threshold.HEAD_OF_HOUSEHOLD": {"2026-01-01.2100-12-31": 18696}
      }'::jsonb,
      baseline_params = (baseline_params - ARRAY[
        'gov.states.ut.tax.income.credits.ctc.reduction.start.HEAD_OF_HOUSEHOLD',
        'gov.states.ut.tax.income.credits.ctc.reduction.start.SINGLE'
      ]) || '{
        "gov.contrib.states.ut.hb210.s2_marriage_credit.in_effect": {"2026-01-01.2100-12-31": false},
        "gov.states.ut.tax.income.credits.taxpayer.phase_out.threshold.HEAD_OF_HOUSEHOLD": {"2026-01-01.2100-12-31": 28045}
      }'::jsonb,
      provisions = (
        SELECT jsonb_agg(
          CASE provision.entry ->> 'label'
            WHEN 'Taxpayer Credit Phase-out' THEN provision.entry || '{
              "baseline": "$28,045",
              "reform": "$18,696",
              "changes": [{"label": "Head of household", "baseline": "$28,045", "reform": "$18,696"}]
              }'::jsonb
            WHEN 'Child Tax Credit Phase-out' THEN '{
              "label": "Child Tax Credit Phase-out",
              "baseline": "$49,000",
              "reform": "Not scored (bill: $27,000)",
              "explanation": "The bill starts the child tax credit''s phase-out at $27,000 for single and head-of-household filers. HB 290, enacted later, set $49,000 for them and $61,000 for joint filers, so this change isn''t scored."
              }'::jsonb
            ELSE provision.entry
          END ORDER BY provision.position)
        FROM jsonb_array_elements(provisions) WITH ORDINALITY AS provision(entry, position))
  WHERE id = 'ut-hb210'
    -- Only the definition and write-up this migration was written for.
    AND md5(provisions::text) = '220477f77f04c671d47fcae33ac96bae'
    AND reform_params = '{
      "_skip_params": [],
      "_use_reform": "ut_hb210",
      "gov.contrib.states.ut.hb210.in_effect": {"2026-01-01.2100-12-31": true},
      "gov.states.ut.tax.income.credits.ctc.reduction.start.HEAD_OF_HOUSEHOLD": {"2026-01-01.2100-12-31": 27000},
      "gov.states.ut.tax.income.credits.ctc.reduction.start.SINGLE": {"2026-01-01.2100-12-31": 27000},
      "gov.states.ut.tax.income.credits.retirement.phase_out.threshold.HEAD_OF_HOUSEHOLD": {"2026-01-01.2100-12-31": 16000},
      "gov.states.ut.tax.income.credits.retirement.phase_out.threshold.SINGLE": {"2026-01-01.2100-12-31": 16000},
      "gov.states.ut.tax.income.credits.ss_benefits.phase_out.threshold.HEAD_OF_HOUSEHOLD": {"2026-01-01.2100-12-31": 45000},
      "gov.states.ut.tax.income.credits.ss_benefits.phase_out.threshold.SINGLE": {"2026-01-01.2100-12-31": 45000},
      "gov.states.ut.tax.income.credits.taxpayer.phase_out.threshold.HEAD_OF_HOUSEHOLD": {"2026-01-01.2100-12-31": 18625.8}
    }'::jsonb;

  IF NOT FOUND AND EXISTS (SELECT FROM public.reform_impacts WHERE id = 'ut-hb210') THEN
    RAISE EXCEPTION 'ut-hb210 has changed since this migration was written: check its definition first';
  END IF;
END $$;

COMMIT;
