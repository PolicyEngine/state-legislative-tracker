# Score Bill

Score a legislative bill by extracting policy changes and running PolicyEngine analysis.

## Arguments
- `$ARGUMENTS` - Bill identifier (e.g., "UT SB60", "OK HB2229") or URL to bill text

## Workflow

### Step 1: Get Bill Text

Use multiple sources to find bill text:

1. **Web Search** first to find bill details:
   ```
   WebSearch: "{State} {BillNumber} {Year} income tax bill text"
   ```

2. **BillTrack50** often has good summaries:
   ```
   https://www.billtrack50.com/billdetail/{bill_id}
   ```

3. **State Legislature** websites for official text:
   - Utah: `https://le.utah.gov/~{year}/bills/static/{bill}.html`
   - Oklahoma: `http://www.oklegislature.gov/BillInfo.aspx?Bill={bill}`
   - etc.

Extract: bill title, sponsor, status, effective date, and the specific policy changes.

### Step 2: Extract Policy Changes

Analyze the bill text to identify:
- **Tax rate changes** (income tax rates, brackets)
- **Credit changes** (EITC, CTC, property tax credits)
- **Deduction changes** (standard deduction, itemized limits)
- **Exemption changes** (personal exemptions, dependent exemptions)
- **Effective dates** for each change

Summarize in structured format:
```
State: [XX]
Bill: [Bill Number]
Title: [Short title]
Sponsor: [Name (Party)]
Status: [In Committee / Passed / Signed]
Effective Date: [YYYY-MM-DD]

Policy Changes:
1. [Description of change 1]
   - Current: [current value]
   - Proposed: [new value]
```

### Step 3: Map to PolicyEngine Parameters

Search policyengine-us GitHub for the corresponding parameters:

1. **Browse the parameter tree** via GitHub API:
   ```
   https://api.github.com/repos/PolicyEngine/policyengine-us/contents/policyengine_us/parameters/gov/states/{state_lower}/tax/income
   ```

2. **Common parameter paths**:
   | Policy Type | Parameter Path |
   |-------------|----------------|
   | Income tax rate (flat) | `gov.states.{state}.tax.income.rate` |
   | Income tax rates (graduated) | `gov.states.{state}.tax.income.rates[N].rate`, `rates.{filing}[N].rate`, `main.{filing}[N].rate` or `rate[N].rate` (DE, MS, RI), by state; check the state's parameters, since a few use other layouts |
   | EITC match | `gov.states.{state}.tax.income.credits.earned_income.eitc_fraction` |
   | CTC | `gov.states.{state}.tax.income.credits.ctc.*` |
   | Standard deduction | `gov.states.{state}.tax.income.deductions.standard.*` |

3. **Fetch the actual YAML** to verify current value:
   ```
   https://raw.githubusercontent.com/PolicyEngine/policyengine-us/master/policyengine_us/parameters/gov/states/{state}/tax/income/credits/earned_income/eitc_fraction.yaml
   ```

4. If a parameter doesn't exist, note it as **"NOT MODELABLE"** and explain why.

### Step 4: Confirm with User

Present the proposed reform configuration:

```
## {State} {BillNumber} - Reform Configuration

**Bill:** {BillNumber} ({Sponsor})
**Title:** {Title}
**Status:** {Status}
**Effective:** Tax years beginning {Date}

### Policy Change
| | Current | Proposed |
|---|---------|----------|
| {Parameter Name} | {current_value} | {new_value} |

### PolicyEngine Parameter
```
{parameter.path.here}
```
- Current value in PE: {value}
- Proposed value: {new_value}

### Proposed Reform Config
```python
{
    "id": "{state}-{bill}-{description}",
    "state": "{state_lower}",
    "label": "{State} {Bill}: {Short Description}",
    "reform": {
        "{parameter.path}": {
            "2026-01-01.2100-12-31": {value}
        }
    }
}
```

**Confirm to proceed?**
```

Wait for user confirmation before continuing.

### Step 5: Add Reform to compute_impacts.py

Edit `scripts/compute_impacts.py`:

1. Add to the `REFORMS` list (~line 44):
   ```python
   {
       "id": "{reform_id}",
       "state": "{state_lower}",
       "label": "{Label}",
       "reform": {
           "{parameter.path}": {
               "2026-01-01.2100-12-31": {value}
           }
       }
   }
   ```

2. Add state to `CONGRESSIONAL_DISTRICTS` if not present (~line 34):
   ```python
   "{STATE}": {
       1: "Congressional District 1",
       2: "Congressional District 2",
       # ... add all districts
   }
   ```

3. Add state FIPS code to `STATE_FIPS` dict (~line 197):
   ```python
   "{STATE}": {fips_code},
   ```

   Common FIPS codes: AL=1, AK=2, AZ=4, CA=6, CO=8, FL=12, GA=13, IL=17, NY=36, OK=40, TX=48, UT=49

### Step 6: Run Computation

```bash
python scripts/compute_impacts.py
```

This will:
- Pick the state dataset (see "State Datasets" below): a new score uses the state's slice of the Microcosm ACS local-area release (the dataset App v3's state reports run on), fetched from a Modal Volume; a bill that already has a score (the 2026 analyses) keeps the `states/{STATE}.h5` files it was computed on, from Hugging Face (`policyengine/policyengine-us-data`)
- Run a baseline and a reform Microsimulation on that dataset, locally
- Compute every result from those two simulations: budget, poverty, winners and losers, deciles and districts
- Write the record to Supabase `reform_impacts` (or to `--output` JSON)

**Data Sources:**
| Impact Type | Source | Dataset |
|-------------|--------|---------|
| Statewide (budget, poverty, deciles) | Local Microsimulation | The chosen state dataset |
| District-level | Local Microsimulation | The same dataset: new scores, ACS local-area slice `766b7c7/{STATE}.h5` (Modal); 2026 scores, `states/{STATE}.h5` (Hugging Face) |

The dataset choice therefore moves the headline revenue number, not only the district map.

Monitor output for:
```
Reform: {Reform Label}
ID: {reform_id} | State: {STATE}
  State dataset: acs-local-766b7c7 (new score; 119th Congress districts)
  Analysis year: 2026
  [1/6] Running microsimulations...
    Downloading {STATE} slice (acs-local-766b7c7) from Modal...
    Running baseline simulation...
  [2/6] Computing budgetary impact...
        Revenue change: ${X}
  ...
  [6/6] Computing decile and district impacts...
  [OK] Complete!
```

### Step 7: Link Reform in states.js (REQUIRED!)

Edit `src/data/states.js` to add the bill to the state's `activeBills` array:

```javascript
{STATE}: {
    // ... existing config ...
    activeBills: [
      {
        bill: "{BillNumber}",
        status: "{In Committee|Passed|Signed}",
        description: "{Short description}",
        url: "{bill_url}",
        reformConfig: {
          id: "{reform_id}",  // Must match compute_impacts.py
          label: "{Label}",
          description: "{Description}",
          reform: {
            "{parameter.path}": {
              "2026": {value}  // Note: simplified date format for frontend
            }
          }
        }
      }
    ],
  },
```

**Important**: The `reformConfig.id` MUST match the `id` in `compute_impacts.py` to link the computed results.

### Step 8: Verify in UI

The dev server should hot-reload. Verify:
1. Click on the state in the map
2. See the bill in "Active Bills" section
3. Click "Analyze Impact" button
4. Confirm all tabs work: Statewide, Districts, Household Calculator

### Step 9: Summary

Output results:
```
## {State} {BillNumber} - Scoring Complete

| Metric | Value |
|--------|-------|
| **Budget Impact** | ${X} million |
| **Poverty Reduction** | {X} pp ({X}%) |
| **Child Poverty Reduction** | {X} pp ({X}%) |
| **Winners** | {X}% of households |
| **Losers** | {X}% |

### Files Modified
- `scripts/compute_impacts.py` - Added reform config
- `src/data/reformImpacts.json` - Computed results (auto-generated)
- `src/data/states.js` - Linked to state's activeBills

### Next Steps
- [ ] Test in UI at http://localhost:5174
- [ ] Add to research.js (optional)
- [ ] Create PR
```

### Step 10: Add to Research (Optional)

If user wants, add to `src/data/research.js`:

```javascript
{
    id: "{reform_id}",
    state: "{STATE}",
    type: "blog",
    status: "planned",  // or "published" if article exists
    title: "{State} {BillNumber}: {Title}",
    description: "{Description}",
    keyFindings: [
      "Budget impact: ${X} million",
      "{X}% of residents benefit",
    ],
    tags: ["{relevant}", "{tags}"],
}
```

## Example Usage

```
/score-bill OK HB2229
/score-bill UT SB60
/score-bill https://www.billtrack50.com/billdetail/1788567
```

## Quick Reference

### Files to Edit
| File | Purpose |
|------|---------|
| `scripts/compute_impacts.py` | REFORMS list, STATE_FIPS, CONGRESSIONAL_DISTRICTS |
| `src/data/states.js` | Link reform to state's activeBills |
| `src/data/research.js` | Optional research entry |
| `src/data/reformImpacts.json` | Auto-generated by computation |

### Parameter Lookup
```
https://api.github.com/repos/PolicyEngine/policyengine-us/contents/policyengine_us/parameters/gov/states/{state}/tax/income
```

### State FIPS Codes
AL=1, AK=2, AZ=4, AR=5, CA=6, CO=8, CT=9, DE=10, FL=12, GA=13, HI=15, ID=16, IL=17, IN=18, IA=19, KS=20, KY=21, LA=22, ME=23, MD=24, MA=25, MI=26, MN=27, MS=28, MO=29, MT=30, NE=31, NV=32, NH=33, NJ=34, NM=35, NY=36, NC=37, ND=38, OH=39, OK=40, OR=41, PA=42, RI=44, SC=45, SD=46, TN=47, TX=48, UT=49, VT=50, VA=51, WA=53, WV=54, WI=55, WY=56

### Requirements
- `policyengine-us` - For local microsimulation
- `modal` and Modal credentials - For the ACS local-area state slices (new scores)
- `huggingface_hub` - For the 2026 scores' state datasets (no fallback to national dataset)

### State Datasets
`compute_impacts.py` picks one per reform (`choose_state_dataset`); `--state-dataset` or `TRACKER_STATE_DATASET` overrides it.

- **New scores** (`acs-local-766b7c7`): each state's slice of the Microcosm ACS local-area release `populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z`, the dataset policyengine.py runs state regions on, with 119th Congress districts. Slices are fetched from the `cpid-populace-slices` Modal Volume, checked against the SHA-256s in `scripts/data/acs_local_766b7c7_slices.json`, and cached in `~/.cache/policyengine-tracker/` (`TRACKER_DATASET_CACHE`).
- **Stored scores**: a score keeps the source it was computed on. An ACS local-area score matches on its build (`dataset_version`), so it stays on 766b7c7 after a later build becomes the default. The 2026 scores (`us-data-cd119`) match on their name: `{STATE}.h5` from https://huggingface.co/policyengine/policyengine-us-data/tree/main/states (pinned revision), cached in `~/.cache/huggingface/`. They stay on these files even when recomputed or extended by a year.
- **publish-reform.yml** has no stored score to read, so it scores every run as new, on the ACS local-area release, unless its `state_dataset` input names a source. `publish_analysis.py` refuses to replace a stored score computed on another dataset unless that input (or `--allow-dataset-change`) is set.
- Both are required for district-level impacts (no fallback to national data). An at-large state's one district is `00` in the ACS local-area release (Alaska 200); the script reads it as district 1 (201), as the 2026 files number it.

**What the ACS local-area release is and isn't calibrated to.** It is calibrated to each state's IRS SOI income distribution (AGI and filer counts by income range), which constrains the tax base. It has no state income tax collections target for any state; the national release has one for 44 states. A new score's baseline state income tax total is therefore not pinned to Census collections. In the 31 states with 2026 bills, under policyengine-us 2.162.1, the 2026 baseline on the ACS local-area slices runs a median 12% above Census FY2025 collections (the 2026 files: 11% below) and above the 2026 files in every state (median 19%); PR #240 has the table. A rate change's revenue effect scales with that base.

**Model version.** The tracker installs the newest policyengine-us (publish-reform.yml), while App v3 runs policyengine-us 2.2.2 through policyengine.py 6.20.0. The two share the dataset but not the model, so the same reform can give different numbers in each. Filling the slices' missing parent ids is needed only because of the newer model.

**Datasets side by side.** The 2026 scores and new scores sit on different datasets, and the home feed's bill cards don't say which; only the analysis footer names it. KS HB2620 scores -$4.98M on the ACS local-area release and -$4.71M on the 2026 files under the same policyengine-us (2.162.1); its stored 2026 score, -$4.04M, came from an older model and data version.
