# Tax and Transfer Bill Tracker

Tracks state and federal tax and transfer legislation relevant to [PolicyEngine](https://policyengine.org), while keeping a state-first browsing experience for state bills. The pipeline scores bills for modelability and computes fiscal impacts using microsimulation.

**Live app:** [policyengine.org/us/bill-tracker](https://www.policyengine.org/us/bill-tracker)

## Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│                         Data Pipeline                               │
│                                                                     │
│  openstates_monitor.py →  /triage-bills  →  /encode-bill            │
│  (find new bills)         (score bills)     (compute impacts)       │
│                                                                     │
│  Runs in CI/cron         Human-in-loop     Human-triggered          │
│  Saves to Supabase       Writes scores     Runs microsimulation     │
│  Creates GitHub issue    Creates GH issue  Creates review PR        │
└─────────────────────────────────────────────────────────────────────┘
         │                       │                     │
         ▼                       ▼                     ▼
┌─────────────────────────────────────────────────────────────────────┐
│                          Supabase                                   │
│  processed_bills  │  research  │  reform_impacts                    │
└─────────────────────────────────────────────────────────────────────┘
         │
         ▼
┌─────────────────────────────────────────────────────────────────────┐
│                     React Frontend (Modal)                           │
│  State-first tracker with a federal workspace and shared analysis    │
└─────────────────────────────────────────────────────────────────────┘
```

## Workflow

### 1. Find bills — `openstates_monitor.py`

Searches OpenStates API for tax/benefit bills across all 50 states. Filters by relevance keywords, saves to Supabase (unscored).

```bash
# Scan specific states
python scripts/openstates_monitor.py --states GA,NY,CT

# Dry run
python scripts/openstates_monitor.py --states GA --dry-run

# Search mode (ad-hoc keyword query)
python scripts/openstates_monitor.py --query "earned income tax credit"
```

### 2. Score bills — `/triage-bills`

Claude Code scores unscored bills for PolicyEngine modelability (0-100). Presents proposed scores for human review before writing to Supabase and creating a GitHub issue.

Automated scoring in `scripts/auto_triage.py` uses `claude-sonnet-5-5` with low effort. It runs on day 3 of the daily bill pipeline or through the manual triage workflow, scoring unscored bills without rescoring existing records.

```
/triage-bills           # Score all unscored bills
/triage-bills GA        # Score only Georgia bills
/triage-bills --limit 5 # Score up to 5 bills
```

**Scoring rubric:**
| Score | Type | Meaning |
|-------|------|---------|
| 80-100 | Parametric | Maps to existing PE parameter (e.g., flat tax rate change) |
| 50-79 | Structural | Modelable but may need new parameters or minor code |
| 20-49 | Structural | Needs significant new code in policyengine-us |
| 0-19 | Not modelable | Administrative/procedural — permanently skipped |

### 3. Encode bills — `/encode-bill`

Full encoding pipeline: researches bill text, maps to PolicyEngine parameters, computes microsimulation impacts (budgetary, poverty, winners/losers, district-level), and creates a review PR.

```
/encode-bill GA SB168
/encode-bill UT SB60
```

Bills start as `in_review` (hidden from dashboard). Merging the PR triggers a GitHub Action that sets status to `published`.

## Setup

### Prerequisites

- Node.js 20+
- Python 3.11+
- [PolicyEngine-US](https://github.com/PolicyEngine/policyengine-us) installed locally

### Environment

Create `.env` with:

```
SUPABASE_URL=<your-supabase-url>
SUPABASE_KEY=<your-service-key>
SUPABASE_ANON_KEY=<your-anon-key>
VITE_SUPABASE_URL=<your-supabase-url>
VITE_SUPABASE_ANON_KEY=<your-anon-key>
VITE_POSTHOG_KEY=<your-posthog-key>
OPENSTATES_API_KEY=<your-openstates-key>
```

### Development

```bash
make install   # Install npm + pip dependencies
make dev       # Start local dev server
make build     # Build for production
```

### Database Migrations

Run SQL migrations in order via Supabase Dashboard:

```
scripts/sql/001_create_tables.sql
scripts/sql/002_add_provisions.sql
scripts/sql/003_add_dataset_hashes.sql
scripts/sql/005_add_reform_type.sql
scripts/sql/023_processed_bills_rls.sql
```

#### Before running 023

`023_processed_bills_rls.sql` turns on row level security for
`processed_bills` and leaves `anon` and `authenticated` able to read it but not
change it. First confirm that the `SUPABASE_KEY` secret holds the Supabase
service role key. If it doesn't, the scripts lose their writes as soon as 023
runs.

023 runs as one statement. If it stops, it changes nothing. It stops if:

- **row level security or the policies aren't as it expects.** It starts from
  row level security off and no policies, or from row level security on and
  exactly the policies it creates, so it's safe to run again. Row level
  security must not be forced in either. Turning it on brings any waiting
  policy into force, and 023's public read policy can show a role more rows
  than an existing policy allows;
- **a view on the table belongs to a role that the current role can't act
  for**, even a read-only view;
- **`anon` or `authenticated` would still hold a privilege other than `SELECT`**
  on the table or a view, or could still use the table's ID sequence, because
  another role granted it or they inherit it. Remove that grant, as the role
  that made it, or that membership;
- **`PUBLIC`, `anon` or `authenticated` has `USAGE` on the table's ID sequence
  but not `SELECT`.** `USAGE` also shows the last value, and 023 revokes it.
  Grant that role `SELECT` on the sequence first;
- **either role has passed on a privilege that 023 revokes.** PostgreSQL then
  reports `dependent privileges exist`.

To see what it will find, run both of these as the role that will run 023:

```sql
select c.relrowsecurity, c.relforcerowsecurity, p.policyname, p.permissive,
  p.roles, p.cmd, p.qual, p.with_check
from pg_class as c
left join pg_policies as p on p.schemaname = 'public' and p.tablename = c.relname
where c.oid = 'public.processed_bills'::regclass;
```

```sql
with recursive dependents(oid) as (
  select 'public.processed_bills'::regclass::oid
  union
  select v.oid
  from dependents as p
  join pg_depend as d on d.refclassid = 'pg_class'::regclass and d.refobjid = p.oid
  join pg_rewrite as r on d.classid = 'pg_rewrite'::regclass and r.oid = d.objid
  join pg_class as v on v.oid = r.ev_class and v.relkind = 'v'
)
select v.oid::regclass as view, pg_get_userbyid(v.relowner) as owner,
  pg_has_role(current_user, v.relowner, 'USAGE') as can_change
from dependents join pg_class as v using (oid)
where v.relkind = 'v';
```

023 doesn't check everything:

- It doesn't look inside functions, or at rules on other tables. Check that no
  `SECURITY DEFINER` function, trigger or rule that `anon` or `authenticated`
  can use writes `processed_bills`.
- A role other than the table's owner or the service key can no longer write
  the table, even with a grant of its own, unless it bypasses row level
  security.
- `anon` and `authenticated` can read every column of `processed_bills`
  afterwards, even if they could read only some before.
- It leaves alone any sequence the table doesn't own.
- It revokes no `SELECT`, but some reads can still fail or return fewer rows: a
  view that calls `nextval()` or `currval()` on the table's sequence, a view
  defined with `FOR UPDATE` or `FOR SHARE`, and any session that sets
  `row_security` to `off`, as `pg_dump` does, unless its role owns the table or
  bypasses row level security.

Afterwards, check that the site still lists bills and that the next scheduled
job saves its updates. Run 023 again after creating or recreating a view on the
table, since a new view starts with the default write grants. If a later
migration has changed the table's policies, 023 stops, so revoke the new view's
write grants by hand.

## Deployment

- **Frontend**: Modal (auto-deploys from `main` via GitHub Actions)
- **Database**: Supabase (PostgreSQL with RLS)
- **Bill monitor**: Run locally or in CI with `python scripts/openstates_monitor.py`

## Claude Code Commands

| Command | Purpose |
|---------|---------|
| `/triage-bills` | Score unscored bills with human review |
| `/encode-bill STATE BILL` | Full encoding pipeline for a specific bill |
| `/score-bill STATE BILL` | Quick score without database writes |
| `/browse-parameters` | Browse PolicyEngine parameter tree |

## Project Structure

```
├── src/                    # React frontend
├── scripts/
│   ├── compute_impacts.py  # Microsimulation + database writes
│   ├── openstates_monitor.py # OpenStates bill discovery pipeline
│   ├── db_schema.py        # Schema formatting utilities
│   └── sql/                # Database migrations
├── .claude/
│   ├── commands/           # Claude Code slash commands
│   └── agents/             # Specialized sub-agents
├── modal_app.py            # Modal deployment config
└── .github/workflows/
    ├── deploy.yml          # Auto-deploy frontend on push to main
    └── publish-bill.yml    # Publish bill on PR merge
```
