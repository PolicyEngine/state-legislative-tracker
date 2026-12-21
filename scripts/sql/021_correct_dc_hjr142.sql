-- Store dc-hjr142's repeal of the DC child tax credit. Run once, as one
-- transaction: an error leaves the row as it was.
--
-- The write-up says the resolution ends DC's $1,000 child tax credit from tax
-- year 2026, but the stored definition holds only the earned income tax credit
-- change, so the credit was never removed.
--
-- The stored 85% match also ran to 2100. Before D.C. Law 26-189, DC's
-- permanent law, without the act the resolution disapproves (D.C. Act 26-217)
-- or its emergency version (D.C. Act 26-214), gave 85% for 2025 to 2028 and
-- 100% from 2029, so the match now ends in 2028.
--
-- The act the resolution disapproves also gave DC its own basic standard
-- deduction from 2025, so under the resolution DC would follow the federal
-- amounts again. D.C. Law 26-189, the Fiscal Year 2027 Budget Support Act of
-- 2026, set DC's own deduction again as of 1 January 2025, for tax years 2025
-- to 2029 (sections 7112(b) and 7113), so this leaves that change out: scoring
-- it would show a tax cut that DC law doesn't give. policyengine-us 2.2.3
-- already has DC's own deduction, from an earlier DC act, and so do later
-- versions. The write-up gains an entry saying the change isn't scored and
-- why. That entry also says the act's other federal exclusions, such as the
-- new deductions for tips, overtime and seniors, aren't scored.
--
-- To undo it: remove gov.states.dc.tax.income.credits.ctc.amount from both
-- columns, end the match's period in 2100 again, and remove the write-up's last
-- entry, "DC Standard Deduction".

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
      }'::jsonb,
      provisions = provisions || '[{
        "label": "DC Standard Deduction",
        "baseline": "$15,300 single / $23,000 head of household / $30,650 joint",
        "reform": "Not scored (resolution: federal $16,100 / $24,150 / $32,200)",
        "explanation": "The resolution disapproves the act that set DC''s own basic standard deduction, so under it DC would follow the federal amounts. D.C. Law 26-189, enacted later, set DC''s own deduction again for tax years 2025 to 2029, so this change isn''t scored. Amounts are for 2026. The act also kept DC from following other federal changes, such as the new deductions for tips, overtime and seniors; those aren''t scored either."
        }]'::jsonb
  WHERE id = 'dc-hjr142'
    -- Only the definition and write-up this migration was written for.
    AND md5(provisions::text) = '27c08eb3cff5ceb4c4e3b71882a73638'
    AND reform_params = '{
      "gov.states.dc.tax.income.credits.eitc.with_children.match": {"2025-01-01.2100-12-31": 0.85}
    }'::jsonb;

  IF NOT FOUND AND EXISTS (SELECT FROM public.reform_impacts WHERE id = 'dc-hjr142') THEN
    RAISE EXCEPTION 'dc-hjr142 has changed since this migration was written: check its definition first';
  END IF;
END $$;

COMMIT;
