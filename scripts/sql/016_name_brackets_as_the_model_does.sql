-- Store every bracket under the model's own name (docs/APP_V3_BILL_CONTRACT.md,
-- section 4), and refuse the older form from now on. Run once, as one
-- transaction: an error in any of its statements leaves every row as it was.
--
-- policyengine-core, API v1 and API v2 name a scale's bracket by its index:
-- gov.states.ga.tax.income.main.single[0].rate. The tracker stored the same
-- bracket as compute_impacts.py walks it, with a "brackets" step:
-- gov.states.ga.tax.income.main.single.brackets[0].rate. This statement
-- renames those names in reform_params, baseline_params and provisions, and
-- adds a check that refuses a row holding the older form.
--
-- Eight scales in policyengine-us are themselves called "brackets", such as
-- gov.irs.income.amt.brackets, whose first rate the model names
-- gov.irs.income.amt.brackets[0].rate. Their names are right as they are: the
-- patterns below leave a ".brackets[" that comes straight after one of the 8
-- paths holding such a scale (gov.irs.income.amt and 7 more), and a
-- _skip_params entry that is one of those paths followed by ".brackets". When
-- policyengine-us adds another scale called "brackets", add the path that
-- holds it to the check in a new migration (drop the check, then add it with
-- the longer list).
--
-- To undo it: drop the check, and write the three columns of each changed
-- row back from E5-2-rows-before.json, the copy of every row read just before
-- the statement ran, which is kept outside this repository.

BEGIN;
SET LOCAL lock_timeout = '10s';
-- Hold off other writes to the table (reads go on) until COMMIT, so the
-- renaming UPDATE below, which reads each row through a subquery, can't
-- write over a change another session commits while it runs.
LOCK TABLE public.reform_impacts IN SHARE ROW EXCLUSIVE MODE;

-- One write-up names a bracket by the word "last", which is bracket 3 for
-- some filing statuses and 4 for others: name each of the five.
UPDATE public.reform_impacts
SET provisions = replace(provisions::text,
      '"parameter": "gov.states.ny.tax.income.supplemental.incremental_benefit.{filing_status}.brackets[last].amount"',
      '"parameters": ['
        '"gov.states.ny.tax.income.supplemental.incremental_benefit.single[3].amount", '
        '"gov.states.ny.tax.income.supplemental.incremental_benefit.joint[4].amount", '
        '"gov.states.ny.tax.income.supplemental.incremental_benefit.separate[3].amount", '
        '"gov.states.ny.tax.income.supplemental.incremental_benefit.surviving_spouse[4].amount", '
        '"gov.states.ny.tax.income.supplemental.incremental_benefit.head_of_household[3].amount"]')::jsonb
WHERE id = 'ny-a05435';

-- ut-hb210 turns policyengine-us's Utah HB 210 reform on by name
-- ("_use_reform"), which only compute_impacts.py reads. Store the model's
-- own switch for it too, over the dates app v3 adds it with today (E5 · 4
-- stops that).
UPDATE public.reform_impacts
SET reform_params = reform_params
      || '{"gov.contrib.states.ut.hb210.in_effect": {"2026-01-01.2100-12-31": true}}'::jsonb
WHERE id = 'ut-hb210'
  AND NOT reform_params ? 'gov.contrib.states.ut.hb210.in_effect';

-- A _skip_params entry is a prefix of the names a built-in reform handles:
-- "schedule.brackets" becomes "schedule", so it still matches
-- "schedule[0].rate" once the names below are renamed.
UPDATE public.reform_impacts
SET reform_params = jsonb_set(reform_params, '{_skip_params}', (
      SELECT jsonb_agg(regexp_replace(skipped.entry, '(?<!gov\.irs\.income\.amt|gov\.contrib\.aca\.ptc_700_fpl_cliff|gov\.contrib\.aca\.ptc_additional_bracket|gov\.contrib\.aca\.ptc_simplified_bracket|gov\.contrib\.states\.ky\.hb13|gov\.contrib\.states\.ky\.hb152|gov\.contrib\.states\.ri\.high_earner_tax|gov\.contrib\.states\.va\.hb979)\.brackets$', '') ORDER BY skipped.position)
      FROM jsonb_array_elements_text(reform_params -> '_skip_params') WITH ORDINALITY AS skipped(entry, position)))
WHERE jsonb_typeof(reform_params -> '_skip_params') = 'array'
  AND (reform_params -> '_skip_params')::text ~ '(?<!gov\.irs\.income\.amt|gov\.contrib\.aca\.ptc_700_fpl_cliff|gov\.contrib\.aca\.ptc_additional_bracket|gov\.contrib\.aca\.ptc_simplified_bracket|gov\.contrib\.states\.ky\.hb13|gov\.contrib\.states\.ky\.hb152|gov\.contrib\.states\.ri\.high_earner_tax|gov\.contrib\.states\.va\.hb979)\.brackets"';

-- scale.brackets[N] becomes scale[N], except for the model's scales that are
-- themselves called "brackets".
UPDATE public.reform_impacts AS bill
SET reform_params = renamed.reform_params,
    baseline_params = renamed.baseline_params,
    provisions = renamed.provisions
FROM (
  SELECT id,
         regexp_replace(reform_params::text, step, '[', 'g')::jsonb AS reform_params,
         regexp_replace(baseline_params::text, step, '[', 'g')::jsonb AS baseline_params,
         regexp_replace(provisions::text, step, '[', 'g')::jsonb AS provisions
  FROM public.reform_impacts,
       (VALUES ('(?<!gov\.irs\.income\.amt|gov\.contrib\.aca\.ptc_700_fpl_cliff|gov\.contrib\.aca\.ptc_additional_bracket|gov\.contrib\.aca\.ptc_simplified_bracket|gov\.contrib\.states\.ky\.hb13|gov\.contrib\.states\.ky\.hb152|gov\.contrib\.states\.ri\.high_earner_tax|gov\.contrib\.states\.va\.hb979)\.brackets\[')) AS old(step)
  WHERE concat(reform_params, baseline_params, provisions) ~ step
) AS renamed
WHERE bill.id = renamed.id;

ALTER TABLE public.reform_impacts
  ADD CONSTRAINT reform_impacts_names_brackets_as_the_model_does CHECK (
    concat(reform_params, baseline_params, provisions)
      !~ '(?<!gov\.irs\.income\.amt|gov\.contrib\.aca\.ptc_700_fpl_cliff|gov\.contrib\.aca\.ptc_additional_bracket|gov\.contrib\.aca\.ptc_simplified_bracket|gov\.contrib\.states\.ky\.hb13|gov\.contrib\.states\.ky\.hb152|gov\.contrib\.states\.ri\.high_earner_tax|gov\.contrib\.states\.va\.hb979)\.brackets\['
  );
COMMIT;
