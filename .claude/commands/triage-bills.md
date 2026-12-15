# Triage Bills

Score unscored bills and create/update per-state GitHub issues for human review.

## Arguments
- `$ARGUMENTS` - Optional: state filter (e.g., "GA") or "--limit 20"

## Workflow

### Step 1: Parse Arguments

Parse `$ARGUMENTS` for:
- A two-letter state code (e.g., "GA", "NY") → filter bills to that state
- `--limit N` → cap the number of bills to score (default: all unscored)

### Step 2: Score the bills (nothing is saved)

Triage v2 (`scripts/triage_core.py`) scores each bill from its text and the state's policyengine-us parameter list, the same scoring the daily pipeline runs. Load the credentials from `.env.local` and write proposals to a scratch file:

```bash
set -a; source .env.local; set +a
pip install --quiet --no-deps policyengine-us   # the parameter list; no model import needed
pip install --quiet supabase "anthropic>=1.9" pyyaml pypdf requests
python scripts/auto_triage.py --state GA --propose /tmp/triage-ga.json   # add --limit N as needed
```

Drop `--state` for every state. Each proposal holds the bill and a `result` with:

- `confidence_score`: modelability, 0-100 (rubric below);
- `priority_score`: 0-100, from breadth and fiscal size (the model's read of the text) plus stage (from the status label; 0 for a dead or vetoed bill), bipartisan sponsors, a companion bill from the other chamber (any processed bill in the state, not only this run's) and ten or more sponsors;
- `reform_type`, `candidate_parameters` (paths from the parameter list; anything not in it is dropped) and `scoring_reasoning`;
- `triage_text_source`: `bill_text` when the model read the bill, `summary` when only the title and summary were available.

Modelability rubric, unchanged from v1:

- **80-100 parametric**: changes only the value of existing parameters, and names at least one of them. A bill scored 80+ with no listed parameter is capped at 79.
- **50-79 structural**: adds or removes brackets, a simple new credit, a restructured program.
- **20-49 structural**: a new program or complex eligibility rules.
- **0-19 not modelable**: administrative, procedural, or outside household taxes and benefits. Saved with `skipped_reason = 'not_modelable'`.

Each bill then falls in a band (`triage_band` in `scripts/triage_core.py`, set from the 2026 backtest):

| Band | Rule | What happens |
|---|---|---|
| Encode automatically | modelability 80+ | `/encode-bill` runs headless and opens a draft review PR, highest priority first, under a daily cap |
| Needs a person | modelability 60-79 and priority 50+ | listed for a person to encode or set aside |
| Hold | everything else from 20 up | listed, no action |
| Not modelable | below 20 | `skipped_reason = 'not_modelable'` |

### Step 3: Present proposals for human review

Read the proposals file and show every bill in a table grouped by state, highest modelability first and highest priority first within a band:

```
### GA (5 bills)

| # | Bill      | Score | Priority | Type       | Parameters                          | Read      | Reasoning                    |
|---|-----------|-------|----------|------------|-------------------------------------|-----------|------------------------------|
| 1 | GA HB12   | 92    | 76       | parametric | gov.states.ga.tax.income.main.rate  | bill_text | Rate cut on the flat rate.   |
| 2 | GA SB448  | 5     | 20       | not_modelable | —                                | summary   | Procedural.                  |
```

Then ask the user to approve, adjust or skip bills. Apply their changes to the proposals file: set `"skip": true` on a bill to leave it unscored, or edit `result.confidence_score`, `result.priority_score` or `result.reform_type`.

### Step 4: Save the approved scores and update the state issues

```bash
python scripts/auto_triage.py --apply /tmp/triage-ga.json
```

This saves each approved result and rebuilds the `[ST] Bill Triage` issue for every state it touched. The issue tables list Score and Priority, highest priority first within each band. The issue's Priority is recomputed when the issue is built, from the stored signals with each bill's current status and companions, so a bill that passed a chamber since triage moves up. Add `--skip-issues` to save without touching the issues.

### Step 5: Show Summary

```
═══════════════════════════════════════════════════════════════════════════
TRIAGE COMPLETE: {N} bills scored across {S} states
═══════════════════════════════════════════════════════════════════════════

GitHub Issues:
  [GA] Bill Triage: {URL}  (X high, Y medium, Z low)
  [NY] Bill Triage: {URL}  (X high, Y medium, Z low)

  {W} bills skipped as not_modelable

Run /encode-bill for bills you want to model.
═══════════════════════════════════════════════════════════════════════════
```

## Example Usage

```
/triage-bills           # Score all unscored bills, update all state issues
/triage-bills GA        # Score only Georgia bills, update GA issue
/triage-bills --limit 5 # Score up to 5 bills
```
