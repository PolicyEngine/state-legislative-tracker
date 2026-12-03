# App v3 bill contract

From the 2027 sessions on, a bill analysis is scored and published through App v3: readers open it under Tracked bills, by state, at `/us/report/bill/{id}`. This file says which tracker fields App v3 reads, who writes each one, and when. The plan is the "Publishing 2027 bills through App v3" section of the 2027 readiness plan (Teamverse p301, milestones p450–p454).

## 1. Lifecycle

| Stage | Writer | Table | Status |
|---|---|---|---|
| Imported | `scripts/openstates_monitor.py` (daily pipeline) | `processed_bills` | `confidence_score = 0` |
| Triaged | `scripts/auto_triage.py` or `/triage-bills` | `processed_bills` | scored; below 20 is `not_modelable` |
| Encoded and scored | `/encode-bill` (by hand, or headless above the triage bar) | `research`, `reform_impacts`, `validation_metadata` | `research.status = in_review` |
| Approved | `publish-bill.yml` when the bill-review PR merges | `research` | `published`, `approved_at` set |
| Recorded | `publish-bill.yml` → `scripts/record_publication.py` | the CRM's `publications` | one record per research id |

App v3's feed shows `published` bill rows only, so merging the review PR is what lists a bill.

## 2. Fields

| Field | Table | Written by | App v3 use |
|---|---|---|---|
| `sponsors` | `processed_bills`, copied to `research` | importer; `/encode-bill` copies it | overview: "Introduced by …" |
| `introduced_date` | `processed_bills`, copied to `research` | importer; `/encode-bill` | overview; days from filing |
| `bill_text_url` | `processed_bills`, copied to `research` | importer; `/encode-bill` | overview: "Bill text" link (falls back to `research.url`) |
| `session_name`, `session_year` | `research` (`session_name` also on `processed_bills`) | `/encode-bill` | session filter (2027 default, 2026 archive) |
| `session_start_date`, `session_end_date`, `session_classification` | `processed_bills` | importer | session filter; special sessions |
| `description` | `research` | `/encode-bill` | overview: what the bill does, neutral wording |
| `app_report_id`, `app_report_url` | `research` | `/encode-bill` after scoring through the Public API | opens the saved report, so readers see the reviewed numbers |
| `review_pr_url`, `approved_at` | `research` | `publish-bill.yml` | provenance; days from filing to approval |
| `comparisons` | `validation_metadata` | comparison step of `/encode-bill` | Validation tab table |
| `calibration_check` | `validation_metadata` | `scripts/readiness_lookup.py` via `/encode-bill` | Validation tab: calibrated and uncalibrated inputs |

Copies onto `research` are deliberate. App v3 reads `research` with `select=*`, so new columns there need no change in App v3. It reads `processed_bills` with a fixed column list, and a list that names a missing column fails the whole read. So App v3 starts selecting the new `processed_bills` columns only after `scripts/sql/009_add_bill_intake_metadata.sql` is applied.

Migrations: `009_add_bill_intake_metadata.sql` (importer columns) first, then `010_add_app_v3_bill_fields.sql`. Both use `ADD COLUMN IF NOT EXISTS`. The importer saves without its columns, printing one warning, until 009 runs.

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
  "pe_estimate": -697798094,
  "ratio": 1.03,
  "band": "under_10",
  "url": "https://…",
  "note": "Individual income tax line only; excludes corporate."
}
```

- `tier`: `official` (state fiscal or revenue office, JCT, CBO), `think_tank`, or `approximation` (our own derivation from administrative data).
- `kind`: `fiscal_note`, `revenue_estimate`, `third_party`, or `scorecard` (our nearest scored bill, with its own ratio).
- `band`, from |ratio − 1|: `under_10`, `10_to_25`, `25_to_50`, `over_50`. These are the thresholds the bill-review PRs already use.
- Every estimate found is recorded, including ones the analysis does not match, following the comparables process (policyengine-scorecard `docs/COMPARABLES.md`).

## 4. The saved report

`/encode-bill` scores through the Public API, which runs the dataset and model version App v3 runs. The calls are `POST /us/policy`, then `GET /us/economy/{id}/over/0?region=state/{st}&time_period={year}`, then `POST /v2/user-reports`. Its UUID is `app_report_id`, and `https://policyengine.org/us/report/{uuid}` opens it for anyone. A CI run needs a Public API machine credential; until one exists, `/encode-bill` keeps scoring with `scripts/compute_impacts.py`.

## 5. The CRM record

When a review PR merges, `publish-bill.yml` marks the bill published, then runs `scripts/record_publication.py`. It reads the research row and posts one record to the CRM (Teamverse) at `POST /api/publications/record`, so the CRM can report each analysis's outreach and page views (Teamverse p454). The CRM keys the record by research id, so a re-run updates it.

| CRM field | From |
|---|---|
| `research_id`, `title`, `state` | `research` |
| `bill_number` | `processed_bills.bill_number` through `legiscan_bill_id`, else the research id (`ga-hb12-2027` → `HB 12`) |
| `session_name`, `session_year` | `research` (`session_name` falls back to `processed_bills`) |
| `bill_page_url` | `{APP_BASE_URL}/us/report/bill/{research_id}` |
| `app_report_url`, `app_report_id` | `research` |
| `review_pr_url`, `approved_at` | `research`, else the merged PR |
| `published_at` | the PR's merge time: merging lists the bill at once |
| `filed_date` | `research.introduced_date` |
| `project_id` | the `CRM_PUBLICATIONS_PROJECT_ID` repository variable, default `p301` |

Fields with no value are left out, so they never blank what the CRM already holds. The CRM computes days from filing.

Secrets: `CRM_PUBLICATIONS_URL` (the CRM backend's base URL) and `CRM_PUBLICATIONS_TOKEN` (the CRM's `PUBLICATIONS_SERVICE_TOKEN`). Until both are set the step prints a notice and records nothing. A CRM error is a warning, never a failed publish. `python scripts/record_publication.py --dry-run` prints the record without sending it.

