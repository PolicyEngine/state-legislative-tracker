# App v3 bill contract

From the 2027 sessions on, a bill analysis is scored and published through App v3: readers open it under Tracked bills, by state, at `/us/report/bill/{id}`. This file says which tracker fields App v3 reads, who writes each one, and when. The plan is the "Publishing 2027 bills through App v3" section of the 2027 readiness plan (Teamverse p301, milestones p450–p454).

## 1. Lifecycle

| Stage | Writer | Table | Status |
|---|---|---|---|
| Imported | `scripts/openstates_monitor.py` (daily pipeline) | `processed_bills` | `confidence_score = 0` |
| Triaged | `scripts/auto_triage.py` or `/triage-bills` | `processed_bills` | scored; below 20 is `not_modelable` |
| Encoded and scored | `/encode-bill` (by hand, or headless above the triage bar) | `research`, `reform_impacts`, `validation_metadata` | `research.status = in_review` |
| Approved | `publish-bill.yml` when the bill-review PR merges | `research` | `published`, `approved_at` set |
| Reported | `publish-bill.yml`'s report job, after the publish, for a bill with no report yet | `research`, `reform_impacts` | `app_report_id` and `app_report_url` set; the row holds the report's numbers |

App v3's feed shows `published` bill rows only (policyengine-app-v2#1658), so merging the review PR is what lists a bill. A review PR from a fork does not publish on merge, because its workflow run gets no secrets; run `gh workflow run publish-bill.yml -f pr=N` to publish it. Until #1658 is live, the feed hides `in_review` rows instead. That has the same effect only because `/encode-bill` always writes `in_review`, so nothing should write a bill row with another unapproved status (`in_progress`, `planned`) before then.

## 2. Fields

| Field | Table | Written by | App v3 use |
|---|---|---|---|
| `sponsors` | `processed_bills`, copied to `research` | importer; `/encode-bill` copies it | overview: "Introduced by …" |
| `introduced_date` | `processed_bills`, copied to `research` | importer; `/encode-bill` | overview; days from filing |
| `bill_text_url` | `processed_bills`, copied to `research` | importer; `/encode-bill` | overview: "Bill text" link (falls back to `research.url`) |
| `session_name`, `session_year` | `research` (`session_name` also on `processed_bills`) | `/encode-bill` | session tabs (2027 default, earlier years as an archive). `session_name` is the OpenStates session identifier, as on `processed_bills` (for example `2027_28`), not a display name, so the overview reads "2027 session" from `session_year` (policyengine-app-v2#1646) |
| `session_start_date`, `session_end_date`, `session_classification` | `processed_bills` | importer | planned: session filter and special sessions. App v3 does not read these yet; the fixed `processed_bills` list in policyengine-app-v2#1658 (`bill_id,state,bill_number,status,legiscan_url,last_action_date`) leaves them out |
| `description` | `research` | `/encode-bill` | overview: what the bill does, neutral wording |
| `app_report_id`, `app_report_url` | `research` | `/encode-bill` after scoring through the Public API; otherwise `publish-bill.yml` when the review PR merges (section 4) | opens the saved report, so readers see the numbers the bill's row holds |
| `review_pr_url`, `approved_at` | `research` | `publish-bill.yml` | provenance; days from filing to approval |
| `comparisons` | `validation_metadata` | comparison step of `/encode-bill` | Validation tab table |
| `calibration_check` | `validation_metadata` | `scripts/readiness_lookup.py` via `/encode-bill` | planned: Validation tab, calibrated and uncalibrated inputs. No App v3 PR reads it yet (a follow-up to policyengine-app-v2#1658) |
| `household_examples` | `reform_impacts` | `/encode-bill` (`scripts/household_examples.py --write`), once migration 013 is applied | planned: the report's household examples, each with "Open in the household builder" (section 5). No App v3 PR reads it yet |

Copies onto `research` are deliberate. App v3 reads `research` with `select=*`, so new columns there need no change in App v3. It reads `processed_bills` and `validation_metadata` with fixed column lists, and a list that names a missing column fails the whole read, so the whole bill feed fails. So App v3 reads a new column on either table in a separate query that can fail on its own, as it does for `comparisons` (policyengine-app-v2#1658) and for `reform_impacts.baseline_params`, or adds it to the fixed list only once the migration is applied everywhere App v3 reads from.

Migrations: `009_add_bill_intake_metadata.sql` (importer columns) first, then `010_add_app_v3_bill_fields.sql`. Both use `ADD COLUMN IF NOT EXISTS`. 009 to 012 were applied to the production database on 3 December 2026, under these file names; a new migration takes the next free number (013 or later). `013_add_household_examples.sql` adds `reform_impacts.household_examples` and is not applied yet; tracker #229 also wants 013, so whichever merges second renumbers. The importer saves without its columns, printing one warning, if 009 is missing.

## 3. Comparison rows

`validation_metadata.comparisons` is an array, one object per estimate:

```json
{
  "source": "Georgia Department of Audits and Accounts",
  "tier": "official",
  "kind": "fiscal_note",
  "estimate": -680000000,
  "unit": "usd",
  "window": "FY2028",
  "multi_year": false,
  "pe_estimate": -697798094,
  "ratio": 1.0262,
  "band": "under_10",
  "url": "https://…",
  "note": "Individual income tax line only; excludes corporate."
}
```

- `tier`: `official` (state fiscal or revenue office, JCT, CBO), `think_tank`, or `approximation` (our own derivation from administrative data).
- `kind`: `fiscal_note`, `revenue_estimate`, `third_party`, or `scorecard` (our nearest scored bill, with its own ratio).
- `ratio` is `pe_estimate / estimate`, rounded to four places; in the example, −697,798,094 / −680,000,000 = 1.0262.
- `window` is the period the estimate covers, when known. `multi_year` is true when the estimate covers more than one year ("over 10 years", "five-year", "FY2027-2031", "biennium", "cumulative"); `window` then holds that span, and `ratio` and `band` are null, because the PolicyEngine estimate is for one year. A range of two adjacent years ("FY2027-28") is one fiscal year. The review PR's table shows such a row as "multi-year window (…), not compared".
- `estimate` is read from the text in `research.key_findings` by `parse_amount` in `scripts/compare_estimates.py`: the first `$` amount (a number without `$` counts only next to "dollars" or "USD", so a count such as "1.2 million filers" is never money). Its sign comes from a minus on the amount itself, then the sign word nearest the amount ("loss", "cut", "increase"), then accounting-style parentheses around a `$` amount ("($5.0M)"); otherwise from PolicyEngine's estimate, which `note` then says. A finding with no amount is left out, with a line in the run's output.
- `band`, from |ratio − 1|: `under_10` (below 0.10), `10_to_25` (0.10 up to 0.25), `25_to_50` (0.25 up to 0.50), `over_50` (0.50 and above). An exact edge goes to the wider band on both sides of 1: ratios of 0.9 and 1.1 are both `10_to_25`. These are the thresholds the bill-review PRs already use. Planned (#246): `band_of` in `scripts/compare_estimates.py` applies them, and rounds |ratio − 1| to four places before it compares, so floating-point error does not move a ratio of 0.9 into `under_10`.
- Every estimate found is recorded, including ones the analysis does not match, following the comparables process (policyengine-scorecard `docs/COMPARABLES.md`).

`validation_metadata.calibration_check` is the result of `lookup()` in `scripts/readiness_lookup.py` (tracker #242) for the bill's state and reform: the same object the script writes as JSON. Its shape is defined there, with the script's tests as examples.

## 4. The saved report

`/encode-bill` scores through API v1, which runs the dataset and model version App v3 runs. Scoring is `POST /us/policy`, then `GET /us/economy/{id}/over/0?region=state/{st}&time_period={year}` for each year. Only a `score_via_api.py --write` or `--save-report` run then saves the report: two `POST /us/simulation`, `POST /us/report` and `PATCH /us/report` with the latest year's result (the year the row's root fields hold), then `POST /v2/team-reports`. Its UUID is `app_report_id`, and `https://policyengine.org/us/report/{uuid}` opens it for anyone. A run without `--write` or `--save-report` (a dry run, or `--output` alone) saves no report and leaves nothing behind in App v3. A CI run needs an API v1 machine credential: the tracker repository secrets `PUBLIC_API_CLIENT_ID` and `PUBLIC_API_CLIENT_SECRET`, added on 3 December 2026 for an API v1 client, whose token must carry two permissions: `internal_api:access`, without which API v1 refuses (401) every request, and `team_reports:write`, which every `/v2/team-reports` request needs as well. The `Score via API v1 or API v2` workflow (`.github/workflows/score-via-api.yml`, started by hand) passes them to the scoring run; for API v1 staging it passes `PUBLIC_API_STAGING_CLIENT_ID` and `PUBLIC_API_STAGING_CLIENT_SECRET` instead, for a staging client whose token must carry the same two permissions. Where they aren't set (including runs on a laptop), `/encode-bill` keeps scoring with `scripts/compute_impacts.py`.

The setting `TRACKER_REPORT_API` chooses the API: unset or `v1` for API v1, as above; `v2` for API v2; `paused` while API v1 report outputs move to API v2. Workflow runs on production read it from the GitHub Actions repository variable `TRACKER_REPORT_API` (unset means API v1); staging runs take the workflow's `staging_report_api` input. Runs on a laptop read it from `.env.local`, and `score_via_api.py --report-api` overrides it for one run, except that it can't lift `paused` for a run that saves or writes. Through API v2, scoring is `POST /v2/policies` (each parameter named by its ID in `GET /v2/model-catalog/parameters`), then for each year `POST /v2/reports` with an economy report for the state, read with `GET /v2/reports/{id}?run_id=` until its run ends; a failed run stops the run before anything is saved. These reports exist once a bill is scored, even on a run without `--write` or `--save-report`; no team report names them, so App v3 lists nothing new. Stored reforms name each parameter as the model does, the name both APIs take: a bracket is `schedule[0].rate`. The check `reform_impacts_names_brackets_as_the_model_does` on `reform_impacts` (migration 016) refuses a row whose `reform_params`, `baseline_params` or `provisions` holds the older form, `schedule.brackets[0].rate`, except inside the 8 scales that policyengine-us itself calls `brackets`: `gov.irs.income.amt.brackets`, `gov.contrib.aca.ptc_700_fpl_cliff.brackets`, `gov.contrib.aca.ptc_additional_bracket.brackets`, `gov.contrib.aca.ptc_simplified_bracket.brackets`, `gov.contrib.states.ky.hb13.brackets`, `gov.contrib.states.ky.hb152.brackets`, `gov.contrib.states.ri.high_earner_tax.brackets` and `gov.contrib.states.va.hb979.brackets`. The check lists the path that holds each of them, such as `gov.irs.income.amt`. When policyengine-us adds another scale called `brackets`, a new migration adds the path that holds it to the check; until then a bill that changes it is refused. `policy_data` sends each stored name as it is, and the API refuses a name the model lacks (API v1's policy check, or API v2's model catalog), so the run stops there: at the bill's policy, before any report is made, or at its baseline policy, after the bill's policy is made. A bill with no baseline policy and no stored `baseline_params` stops earlier, before any policy is made, when the installed policyengine-us (the workflow installs it for scoring) reads current law and lacks one of its names. A `--write` or `--save-report` run then saves or changes the bill's team report naming the latest year's API v2 report and its run (`report_id`, `current_run_id`); no API v1 simulation or report is made. The row's `policy_id` is null, since the column holds API v1 policy numbers; `model_notes` keeps the API v2 IDs (`policy_id`, `baseline_policy_id`, `report_id`, `run_id`) with `scored_via` set to `api_v2`. `paused` refuses `--write`, `--save-report`, `--delete-report` and `replace_temporary_reports.py --apply`; a run that only scores still scores, through API v1. A team report that still names an API v1 report the move hasn't reached refuses an API v2 report (400), and the run stops. The other way round, API v1 won't point a team report that names an API v2 report back at an API v1 report, so an API v1 `--write` run first reads the bill's team report (`GET /v2/team-reports/{id}`) and stops before scoring when it names one: a bill last written through API v2, or one API v1's move of saved records reached.

A later `--write` run for the same bill keeps the bill's team report: `PATCH /v2/team-reports/{app_report_id}` points it at the new report, so its UUID and link stay the same and no older report is left behind. If API v1 has no team report of the tracker's client with that ID (404: it is gone, or it is a temporary user-report association saved before team reports), the run saves a new team report, links the bill to it, and leaves the old one as it is. Any other refusal stops the run.

The bill's report is a team report: a user-report association with no user, which API v1 holds for the server client that created it, the tracker's. Only that client can read it through `/v2/team-reports`, change it or delete it; any other client gets 404. Anyone can open it at `/us/report/{id}`, like any saved report. So the tracker keeps no owner for it, and every `--write`, `--delete-report` and replacement run must use the same production client, the one in `PUBLIC_API_CLIENT_ID`: for any other client the bill's team report answers 404. `score_via_api.py --delete-report` deletes it and clears the bill's link. `--save-report` saves a team report and writes nothing to Supabase: that is how a run against API v1 staging saves one, and there it prints only the team report's ID, because App v3 at policyengine.org opens API v1 production's reports alone. `--write` and `--delete-report` refuse any API but API v1 production. A `--write` run that saves a new team report but can't store the bill's link deletes that team report again, since API v1 lists no client's team reports.

Before team reports, `--write` saved each bill's report as a user-report association under a random `PolicyEngine-Unauthenticated-User` UUID per bill. API v1 takes that UUID as the owner's only credential, so it was kept only in the private `app_report_owners` table (`014_add_app_report_owners.sql`). `scripts/replace_temporary_reports.py --apply`, run once against API v1 production after API v1 lets a team report name an API v1 report, gives each such bill a team report naming the same API v1 report, stores its link, deletes the temporary associations as their owner, and deletes the owner rows. Links posted before the replacement, in earlier bill-review PRs, name the deleted temporary associations and stop opening; the bill's link is then `research.app_report_url`. `015_drop_app_report_owners.sql` then drops the table; it refuses while a row remains. Until then, never print an owner or put one in the repository, a PR or a log.

**A bill published without a report.** A bill encoded without the credential has no report when its review PR merges: every auto-encode run, since its model job holds no credential and its publish job writes `compute_impacts.py`'s numbers, and a local `/encode-bill` run without `PUBLIC_API_CLIENT_ID`. `publish-bill.yml`'s `report` job makes it once the bill is published (`scripts/report_on_publish.py`): a `score_via_api.py --write` run for the years the stored row holds (from the first year under `model_notes.impacts_by_year` through the last with `--multi-year`, or `model_notes.analysis_year` alone), with the production credential, in `score-via-api.yml`'s concurrency group. `--write` replaces the row's numbers with the API's, so the `comment` job posts on the review PR each year's revenue change as reviewed beside the report's, with both model versions and datasets. A bill that already has a report keeps it, and nothing is scored. The deploy doesn't wait for the report, and a report that isn't made (a failed or paused run, or a job cancelled while it waited behind another score) leaves the bill published; the comment then says why, and running `publish-bill.yml` again for the PR makes it.

## 5. Household examples

Each analyzed bill gets example households, normally three. They're chosen for the bill in `/encode-bill`, computed under current law and under the bill for the analysis year through the Public API, reviewed in the bill-review PR, and shown in the App v3 bill report. As with the society-wide numbers, App v3 shows the stored, reviewed numbers, and "Open in the household builder" recomputes live from `household`.

`reform_impacts.household_examples` (JSONB, `013_add_household_examples.sql`) holds them; null means none yet. `/encode-bill` writes it with `scripts/household_examples.py --write` once the migration is applied; until then the script stops with a message and the table goes in the PR body only. When App v3 starts reading it, it should do so in a separate query that can fail on its own, as it reads `baseline_params`, until 013 is applied everywhere App v3 reads from.

```json
{
  "year": 2027,
  "computed_at": "2027-01-20T15:00:00Z",
  "model_version": "policyengine-us 2.2.2",
  "via": "public_api",
  "examples": [
    {
      "id": "single-parent-two-children",
      "label": "Single parent with two children, earning $35,000",
      "reason": "The bill's new credit goes to families with children under 6 and incomes under $50,000.",
      "household": {
        "people": {
          "you": {"age": {"2027": 32}, "employment_income": {"2027": 35000}},
          "your first dependent": {"age": {"2027": 3}, "is_tax_unit_dependent": {"2027": true}},
          "your second dependent": {"age": {"2027": 7}, "is_tax_unit_dependent": {"2027": true}}
        },
        "tax_units": {"your tax unit": {"members": ["you", "your first dependent", "your second dependent"]}},
        "families": {"your family": {"members": ["…"]}},
        "spm_units": {"your household": {"members": ["…"]}},
        "marital_units": {
          "your marital unit": {"members": ["you"]},
          "your first dependent's marital unit": {"members": ["your first dependent"]},
          "your second dependent's marital unit": {"members": ["your second dependent"]}
        },
        "households": {"your household": {"members": ["…"], "state_name": {"2027": "GA"}}}
      },
      "summary": {"adults": 1, "children": 2, "children_ages": [3, 7], "earnings": 35000, "filing_status": "HEAD_OF_HOUSEHOLD", "state": "GA"},
      "baseline": {"household_net_income": 41234, "state_income_tax": 812, "federal_income_tax": -4100, "household_benefits": 5200},
      "reform": {"household_net_income": 41684, "state_income_tax": 362, "federal_income_tax": -4100, "household_benefits": 5200},
      "net_income_change": 450,
      "changes": [
        {"variable": "ga_ctc", "label": "Georgia child tax credit", "baseline": 0, "reform": 450}
      ]
    }
  ]
}
```

- **Count and amounts:** 1 to 3 examples; three is the norm. Amounts are annual dollars for `year`, rounded to whole dollars (halves away from zero).
- **`household`** is the situation sent to the model, inputs only, in the shape and with the names App v3's household builder uses (`you`, `your partner`, `your first dependent`, `your tax unit`, `your household`), so the builder opens it as is. The Public API reads the household's year from the age of `you`.
- **`baseline` and `reform`** hold four amounts: `household_net_income`, `state_income_tax`, `federal_income_tax` (the model's `income_tax`) and `household_benefits`.
- **`net_income_change`** is `reform.household_net_income` − `baseline.household_net_income`, taken from the rounded amounts so the stored numbers add up.
- **`changes`** lists only the model's yearly dollar variables whose value changed by at least $1, each summed over the household's members, largest absolute change first, at most 5. `label` is the model's label. Four kinds of line are left out:
  - the four amounts above;
  - variables the model defines as sums of others (their parts show the change);
  - totals that restate them (other net income measures, total tax, poverty gaps);
  - a line whose rounded before and after equal a headline amount's, and an intermediate stage of a computed amount (a name with `_before_`) whose rounded before and after equal a line already listed. Two other lines with the same before and after are both listed: two credits of $450 each are two changes.
- **`summary`** describes the household; `filing_status` is the one the model computed.
- **`id`** is kebab-case and unique within the bill. **`label` and `reason`** are plain English, one sentence each, with no advocacy (PolicyEngine is nonpartisan): who the household is, and why it shows the bill's effect.
- **`model_version`** is the policyengine-us version the Public API reports in `/us/metadata`. **`via`** is `public_api`.
- **Choosing the three** (in `/encode-bill`), all living in the bill's state:
  1. the household the bill's main provision targets, at a typical income for that group;
  2. a typical household for the state (for example married, two children, near the state's median household income);
  3. a contrast that shows the bill's shape: where a phase-out or cap bites, a higher earner, or a household the bill leaves unchanged.

`problems()` in `scripts/household_examples.py` checks an object against these rules, and the script refuses to write one that fails.
