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

023 turns on row level security for `processed_bills`, which brings any policy already on the table into force. List those policies before running it:

```sql
select policyname, permissive, roles, cmd, qual, with_check
from pg_policies
where schemaname = 'public' and tablename = 'processed_bills';
```

Check whether existing restrictive `SELECT` or `ALL` policies will filter the
bill feed for `anon` or `authenticated`. Verify that the writers use the
Supabase service key before applying 023. If they don't, they lose their writes
as soon as it runs.

Also list the views built on the table, directly or through other views, and
their owners:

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

Run that query as the role that will run 023. If `can_change` is false for any
view, even a read-only one, 023 stops without changing anything. It also stops
without changing anything if `anon` or `authenticated` could still write the
table, its ID sequence or a view afterwards, because a role other than the owner
granted the access or they inherit it from another role. Remove that grant, as
the role that made it, or that membership. If either role has passed on a grant
of its own, 023 stops with `dependent privileges exist`.

023 doesn't look inside functions, or at rules on other tables. Before running
it, check that no `SECURITY DEFINER` function, trigger or rule that `anon` or
`authenticated` can use writes `processed_bills`.

The migration gives `anon` and `authenticated` `SELECT` on every column of
`processed_bills`, even if they could read only some before. It revokes no
`SELECT` privilege on the table or its views, so views keep working for everyone
who can read them, unless an existing policy filters the rows their owners see.
Check the app's own reads after running it.

Run 023 again after creating or recreating a dependent view, to remove write
privileges supplied by default grants.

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
