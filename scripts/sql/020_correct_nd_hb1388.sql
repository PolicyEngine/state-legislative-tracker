-- Give nd-hb1388 its 2026 income tax brackets. Run once, as one transaction: an
-- error leaves the row as it was.
--
-- HB 1388 sets every filing status's brackets from the single filer's: the same
-- for separate filers, 1.5 times for heads of household and twice for joint
-- filers and surviving spouses. It indexes them each year. The row stores the
-- amounts for 2025 and applies them to every later year, so in 2026 it sets
-- single and separate filers' thresholds below current law's single thresholds
-- ($48,475 instead of $49,575) and raises tax for people the bill leaves alone.
--
-- 2025 keeps its amounts. From 2026 each status gets its multiple of the 2026
-- single thresholds, $49,575 and $250,400. The single thresholds go: they are
-- current law in every year. The write-up's "before" amounts were 2024's; it
-- now gives 2026 and 2025 against current law for the same year.
--
-- Years after 2026 hold the 2026 amounts until the model's indexed ones are
-- added.
--
-- baseline_params holds current law as policyengine-us 2.2.3 has it, the version
-- API v1 runs.
--
-- To undo it: write the three columns back from the pull request, which quotes
-- what they held.

BEGIN;
SET LOCAL lock_timeout = '10s';

DO $$
BEGIN
  UPDATE public.reform_impacts
  SET reform_params = '{
        "gov.states.nd.tax.income.credits.marriage_penalty.maximum": {"2025-01-01.2100-12-31": 0},
        "gov.states.nd.tax.income.rates.joint[1].threshold": {"2025-01-01.2025-12-31": 96950, "2026-01-01.2100-12-31": 99150},
        "gov.states.nd.tax.income.rates.joint[2].threshold": {"2025-01-01.2025-12-31": 489650, "2026-01-01.2100-12-31": 500800},
        "gov.states.nd.tax.income.rates.surviving_spouse[1].threshold": {"2025-01-01.2025-12-31": 96950, "2026-01-01.2100-12-31": 99150},
        "gov.states.nd.tax.income.rates.surviving_spouse[2].threshold": {"2025-01-01.2025-12-31": 489650, "2026-01-01.2100-12-31": 500800},
        "gov.states.nd.tax.income.rates.separate[1].threshold": {"2025-01-01.2025-12-31": 48475, "2026-01-01.2100-12-31": 49575},
        "gov.states.nd.tax.income.rates.separate[2].threshold": {"2025-01-01.2025-12-31": 244825, "2026-01-01.2100-12-31": 250400},
        "gov.states.nd.tax.income.rates.head_of_household[1].threshold": {"2025-01-01.2025-12-31": 72713, "2026-01-01.2100-12-31": 74363},
        "gov.states.nd.tax.income.rates.head_of_household[2].threshold": {"2025-01-01.2025-12-31": 367238, "2026-01-01.2100-12-31": 375600}
      }'::jsonb,
      baseline_params = '{
        "gov.states.nd.tax.income.credits.marriage_penalty.maximum": {"2025-01-01.2025-12-31": 312, "2026-01-01.2100-12-31": 319.0708287759625},
        "gov.states.nd.tax.income.rates.joint[1].threshold": {"2025-01-01.2025-12-31": 80975, "2026-01-01.2100-12-31": 82800},
        "gov.states.nd.tax.income.rates.joint[2].threshold": {"2025-01-01.2025-12-31": 298075, "2026-01-01.2100-12-31": 304850},
        "gov.states.nd.tax.income.rates.surviving_spouse[1].threshold": {"2025-01-01.2025-12-31": 80975, "2026-01-01.2100-12-31": 82800},
        "gov.states.nd.tax.income.rates.surviving_spouse[2].threshold": {"2025-01-01.2025-12-31": 298075, "2026-01-01.2100-12-31": 304850},
        "gov.states.nd.tax.income.rates.separate[1].threshold": {"2025-01-01.2025-12-31": 40475, "2026-01-01.2100-12-31": 41400},
        "gov.states.nd.tax.income.rates.separate[2].threshold": {"2025-01-01.2025-12-31": 149025, "2026-01-01.2100-12-31": 152425},
        "gov.states.nd.tax.income.rates.head_of_household[1].threshold": {"2025-01-01.2025-12-31": 64950, "2026-01-01.2100-12-31": 66400},
        "gov.states.nd.tax.income.rates.head_of_household[2].threshold": {"2025-01-01.2025-12-31": 271450, "2026-01-01.2100-12-31": 277600}
      }'::jsonb,
      provisions = '[
        {
          "baseline": "$82,800 / $304,850",
          "bill_section": "Section 1, subsection 1(b) of 57-38-30.3",
          "changes": [
            {
              "label": "1.95% bracket start",
              "baseline": "$82,800",
              "reform": "$99,150"
            },
            {
              "label": "2.50% bracket start",
              "baseline": "$304,850",
              "reform": "$500,800"
            }
          ],
          "explanation": "Widens married-filing-jointly and surviving spouse bracket thresholds to exactly double the single filer thresholds, eliminating the structural marriage penalty. In 2026 the 1.95% bracket starts at $99,150 (current law: $82,800) and the 2.50% bracket starts at $500,800 (current law: $304,850). In 2025 they start at $96,950 and $489,650 (current law: $80,975 and $298,075).",
          "label": "MFJ/Surviving Spouse Bracket Thresholds (2x Single)",
          "parameters": [
            "gov.states.nd.tax.income.rates.joint[1].threshold",
            "gov.states.nd.tax.income.rates.joint[2].threshold",
            "gov.states.nd.tax.income.rates.surviving_spouse[1].threshold",
            "gov.states.nd.tax.income.rates.surviving_spouse[2].threshold"
          ],
          "reform": "$99,150 / $500,800"
        },
        {
          "baseline": "$41,400 / $152,425",
          "bill_section": "Section 1, subsection 1(a) of 57-38-30.3 (MFS merged into single schedule)",
          "changes": [
            {
              "label": "1.95% bracket start",
              "baseline": "$41,400",
              "reform": "$49,575"
            },
            {
              "label": "2.50% bracket start",
              "baseline": "$152,425",
              "reform": "$250,400"
            }
          ],
          "explanation": "Merges the married-filing-separately schedule into the single filer schedule, so its thresholds equal the single filer thresholds, which the bill leaves at current law. In 2026 the 1.95% bracket starts at $49,575 (current law: $41,400) and the 2.50% bracket starts at $250,400 (current law: $152,425). In 2025 they start at $48,475 and $244,825 (current law: $40,475 and $149,025).",
          "label": "MFS Bracket Thresholds (Merged with Single)",
          "parameters": [
            "gov.states.nd.tax.income.rates.separate[1].threshold",
            "gov.states.nd.tax.income.rates.separate[2].threshold"
          ],
          "reform": "$49,575 / $250,400"
        },
        {
          "baseline": "$66,400 / $277,600",
          "bill_section": "Section 1, subsection 1(c) of 57-38-30.3 (renumbered from 1(d))",
          "changes": [
            {
              "label": "1.95% bracket start",
              "baseline": "$66,400",
              "reform": "$74,363"
            },
            {
              "label": "2.50% bracket start",
              "baseline": "$277,600",
              "reform": "$375,600"
            }
          ],
          "explanation": "Widens head-of-household bracket thresholds to exactly 1.5x the single filer thresholds. In 2026 the 1.95% bracket starts at $74,363 (current law: $66,400) and the 2.50% bracket starts at $375,600 (current law: $277,600). In 2025 they start at $72,713 and $367,238 (current law: $64,950 and $271,450).",
          "label": "Head of Household Bracket Thresholds (1.5x Single)",
          "parameters": [
            "gov.states.nd.tax.income.rates.head_of_household[1].threshold",
            "gov.states.nd.tax.income.rates.head_of_household[2].threshold"
          ],
          "reform": "$74,363 / $375,600"
        },
        {
          "baseline": "$319 maximum",
          "bill_section": "Section 2 (removes from credit list in 57-38-30.3(7)(i)) and Section 3 (repeals 57-38-01.28)",
          "explanation": "Repeals the marriage penalty tax credit (NDCC 57-38-01.28). The credit, capped at $312 in 2025 and an estimated $319 in 2026, partially offset the marriage penalty for joint filers. With the bracket restructuring eliminating the structural penalty, the credit is no longer needed.",
          "label": "Marriage Penalty Credit Repeal",
          "parameter": "gov.states.nd.tax.income.credits.marriage_penalty.maximum",
          "reform": "$0 (repealed)"
        }
      ]'::jsonb
  WHERE id = 'nd-hb1388'
    -- Only the definition and write-up this migration was written for.
    AND md5(provisions::text) = '6f94628e4dc09838b43f2f71f78a5d66'
    AND baseline_params = '{
      "gov.states.nd.tax.income.credits.marriage_penalty.maximum": {"2025-01-01.2100-12-31": 312},
      "gov.states.nd.tax.income.rates.head_of_household[1].threshold": {"2025-01-01.2100-12-31": 64950},
      "gov.states.nd.tax.income.rates.head_of_household[2].threshold": {"2025-01-01.2100-12-31": 271450},
      "gov.states.nd.tax.income.rates.joint[1].threshold": {"2025-01-01.2100-12-31": 80975},
      "gov.states.nd.tax.income.rates.joint[2].threshold": {"2025-01-01.2100-12-31": 298075},
      "gov.states.nd.tax.income.rates.separate[1].threshold": {"2025-01-01.2100-12-31": 40475},
      "gov.states.nd.tax.income.rates.separate[2].threshold": {"2025-01-01.2100-12-31": 149025},
      "gov.states.nd.tax.income.rates.single[1].threshold": {"2025-01-01.2100-12-31": 48475},
      "gov.states.nd.tax.income.rates.single[2].threshold": {"2025-01-01.2100-12-31": 244825},
      "gov.states.nd.tax.income.rates.surviving_spouse[1].threshold": {"2025-01-01.2100-12-31": 80975},
      "gov.states.nd.tax.income.rates.surviving_spouse[2].threshold": {"2025-01-01.2100-12-31": 298075}
    }'::jsonb
    AND reform_params = '{
        "gov.states.nd.tax.income.credits.marriage_penalty.maximum": {"2025-01-01.2100-12-31": 0},
        "gov.states.nd.tax.income.rates.head_of_household[1].threshold": {"2025-01-01.2100-12-31": 72713},
        "gov.states.nd.tax.income.rates.head_of_household[2].threshold": {"2025-01-01.2100-12-31": 367238},
        "gov.states.nd.tax.income.rates.joint[1].threshold": {"2025-01-01.2100-12-31": 96950},
        "gov.states.nd.tax.income.rates.joint[2].threshold": {"2025-01-01.2100-12-31": 489650},
        "gov.states.nd.tax.income.rates.separate[1].threshold": {"2025-01-01.2100-12-31": 48475},
        "gov.states.nd.tax.income.rates.separate[2].threshold": {"2025-01-01.2100-12-31": 244825},
        "gov.states.nd.tax.income.rates.single[1].threshold": {"2025-01-01.2100-12-31": 48475},
        "gov.states.nd.tax.income.rates.single[2].threshold": {"2025-01-01.2100-12-31": 244825},
        "gov.states.nd.tax.income.rates.surviving_spouse[1].threshold": {"2025-01-01.2100-12-31": 96950},
        "gov.states.nd.tax.income.rates.surviving_spouse[2].threshold": {"2025-01-01.2100-12-31": 489650}
      }'::jsonb;

  IF NOT FOUND AND EXISTS (SELECT FROM public.reform_impacts WHERE id = 'nd-hb1388') THEN
    RAISE EXCEPTION 'nd-hb1388 has changed since this migration was written: check its definition first';
  END IF;
END $$;

COMMIT;
