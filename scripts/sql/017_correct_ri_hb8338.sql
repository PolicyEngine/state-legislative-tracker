-- Give ri-hb8338's phase-out to every filing status (#268, step 2). Run once,
-- as one transaction: an error leaves the row as it was.
--
-- policyengine-us #8639 split the stepped phase-out's increment and threshold
-- into one parameter per filing status. The bill is stored with the two names
-- from before the split, which the model no longer has, so it can't be scored
-- and app v3 can't open it.
--
-- Every filing status gets the one amount stored today. Both are 0 in current
-- law.
--
-- The write-up said Rhode Island has no child tax credit. The state has since
-- enacted one of $330 for 2027, which policyengine-us replaces with the bill's
-- while the bill is on, so two "before" amounts now give it. The dependent
-- exemption's "before" amount is now the model's estimate for 2027, the year the
-- bill starts.
--
-- To undo it: put the two old names back, remove the ten new ones from both
-- columns, and put back the write-up's three entries, which the pull request
-- quotes.

BEGIN;
SET LOCAL lock_timeout = '10s';

DO $$
BEGIN
  UPDATE public.reform_impacts
  SET reform_params = (reform_params - ARRAY[
        'gov.contrib.states.ri.ctc.stepped_phaseout.increment',
        'gov.contrib.states.ri.ctc.stepped_phaseout.threshold'
      ]) || '{
        "gov.contrib.states.ri.ctc.stepped_phaseout.increment.SINGLE": {"2027-01-01.2100-12-31": 7590},
        "gov.contrib.states.ri.ctc.stepped_phaseout.increment.JOINT": {"2027-01-01.2100-12-31": 7590},
        "gov.contrib.states.ri.ctc.stepped_phaseout.increment.HEAD_OF_HOUSEHOLD": {"2027-01-01.2100-12-31": 7590},
        "gov.contrib.states.ri.ctc.stepped_phaseout.increment.SURVIVING_SPOUSE": {"2027-01-01.2100-12-31": 7590},
        "gov.contrib.states.ri.ctc.stepped_phaseout.increment.SEPARATE": {"2027-01-01.2100-12-31": 7590},
        "gov.contrib.states.ri.ctc.stepped_phaseout.threshold.SINGLE": {"2027-01-01.2100-12-31": 265965},
        "gov.contrib.states.ri.ctc.stepped_phaseout.threshold.JOINT": {"2027-01-01.2100-12-31": 265965},
        "gov.contrib.states.ri.ctc.stepped_phaseout.threshold.HEAD_OF_HOUSEHOLD": {"2027-01-01.2100-12-31": 265965},
        "gov.contrib.states.ri.ctc.stepped_phaseout.threshold.SURVIVING_SPOUSE": {"2027-01-01.2100-12-31": 265965},
        "gov.contrib.states.ri.ctc.stepped_phaseout.threshold.SEPARATE": {"2027-01-01.2100-12-31": 265965}
      }'::jsonb,
      baseline_params = baseline_params || '{
        "gov.contrib.states.ri.ctc.stepped_phaseout.increment.SINGLE": {"2027-01-01.2100-12-31": 0},
        "gov.contrib.states.ri.ctc.stepped_phaseout.increment.JOINT": {"2027-01-01.2100-12-31": 0},
        "gov.contrib.states.ri.ctc.stepped_phaseout.increment.HEAD_OF_HOUSEHOLD": {"2027-01-01.2100-12-31": 0},
        "gov.contrib.states.ri.ctc.stepped_phaseout.increment.SURVIVING_SPOUSE": {"2027-01-01.2100-12-31": 0},
        "gov.contrib.states.ri.ctc.stepped_phaseout.increment.SEPARATE": {"2027-01-01.2100-12-31": 0},
        "gov.contrib.states.ri.ctc.stepped_phaseout.threshold.SINGLE": {"2027-01-01.2100-12-31": 0},
        "gov.contrib.states.ri.ctc.stepped_phaseout.threshold.JOINT": {"2027-01-01.2100-12-31": 0},
        "gov.contrib.states.ri.ctc.stepped_phaseout.threshold.HEAD_OF_HOUSEHOLD": {"2027-01-01.2100-12-31": 0},
        "gov.contrib.states.ri.ctc.stepped_phaseout.threshold.SURVIVING_SPOUSE": {"2027-01-01.2100-12-31": 0},
        "gov.contrib.states.ri.ctc.stepped_phaseout.threshold.SEPARATE": {"2027-01-01.2100-12-31": 0}
      }'::jsonb,
      provisions = (
        SELECT jsonb_agg(
          CASE provision.entry ->> 'label'
            WHEN 'Child Tax Credit' THEN provision.entry || '{
              "baseline": "$330 refundable credit per child under 19",
              "explanation": "Sets a refundable child tax credit of $660 per qualifying child (age 18 or under) from tax year 2027."
              }'::jsonb
            WHEN 'Phaseout' THEN provision.entry || '{
              "baseline": "20pp reduction per $2,875 above $88,500 AGI (joint filers: per $3,590 above $110,640)"
              }'::jsonb
            WHEN 'Dependent Exemption' THEN provision.entry || '{
              "baseline": "$5,400 exemption per dependent"
              }'::jsonb
            ELSE provision.entry
          END ORDER BY provision.position)
        FROM jsonb_array_elements(provisions) WITH ORDINALITY AS provision(entry, position))
  WHERE id = 'ri-hb8338'
    -- Only the two values and the write-up this migration replaces.
    AND md5(provisions::text) = 'c067aefaf8a579de6020e018e81a9877'
    AND reform_params -> 'gov.contrib.states.ri.ctc.stepped_phaseout.increment'
        = '{"2027-01-01.2100-12-31": 7590}'::jsonb
    AND reform_params -> 'gov.contrib.states.ri.ctc.stepped_phaseout.threshold'
        = '{"2027-01-01.2100-12-31": 265965}'::jsonb;

  IF NOT FOUND AND EXISTS (SELECT FROM public.reform_impacts WHERE id = 'ri-hb8338') THEN
    RAISE EXCEPTION 'ri-hb8338 has changed since this migration was written: check its definition first';
  END IF;
END $$;

COMMIT;
