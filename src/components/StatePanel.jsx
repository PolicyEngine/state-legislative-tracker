import { memo, useState } from "react";
import { stateData } from "../data/states";
import { useData } from "../context/DataContext";
import ResearchCard from "./ResearchCard";
import { StateBillActivity, StageBadge, useProcessedBills } from "./BillActivityFeed";
import { colors, typography, spacing } from "../designTokens";
import { track } from "../lib/analytics";
import SessionFilterBar from "./SessionFilterBar";
import {
  billKey,
  findProcessedValue,
  indexProcessedBills,
  parseResearchId,
  researchBillKey,
} from "../lib/researchId";
import {
  ALL_ACTIVITY_SCOPE,
  ALL_YEARS,
  CURRENT_SCOPE,
  buildSessionYearSet,
  collectYears,
  extractYearsFromText,
  matchesSessionScope,
  matchesYearFilter,
} from "../lib/sessionFilters";

const CalendarIcon = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
    <path strokeLinecap="round" strokeLinejoin="round" d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z" />
  </svg>
);

const BillIcon = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
    <path strokeLinecap="round" strokeLinejoin="round" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
  </svg>
);

const LinkIcon = () => (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke={colors.text.tertiary} strokeWidth="2" style={{ flexShrink: 0, marginTop: "2px" }}>
    <path strokeLinecap="round" strokeLinejoin="round" d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4M14 4h6m0 0v6m0-6L10 14" />
  </svg>
);

const CalculatorIcon = () => (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
    <rect x="4" y="2" width="16" height="20" rx="2" />
    <line x1="8" y1="6" x2="16" y2="6" />
    <line x1="8" y1="10" x2="8" y2="10.01" />
    <line x1="12" y1="10" x2="12" y2="10.01" />
    <line x1="16" y1="10" x2="16" y2="10.01" />
  </svg>
);

// Section Header component
function SectionHeader({ children }) {
  return (
    <h3 style={{
      margin: `0 0 ${spacing.md}`,
      color: colors.text.tertiary,
      fontSize: typography.fontSize.xs,
      fontWeight: typography.fontWeight.semibold,
      fontFamily: typography.fontFamily.primary,
      textTransform: "uppercase",
      letterSpacing: "0.5px",
    }}>{children}</h3>
  );
}

// Rendered with key={stateAbbr} in App, so switching states remounts the panel
// and the filter state resets without a reset-on-prop-change effect.
const StatePanel = memo(({ stateAbbr, onBillSelect }) => {
  const state = stateData[stateAbbr];
  const { getBillsForState, getResearchForState } = useData();
  const { bills: pipelineBills } = useProcessedBills(stateAbbr);
  const [selectedScope, setSelectedScope] = useState(CURRENT_SCOPE);
  const [selectedYear, setSelectedYear] = useState(ALL_YEARS);

  if (!state) return null;

  const bills = getBillsForState(stateAbbr);
  const research = getResearchForState(stateAbbr);
  const sessionYears = extractYearsFromText(state.session.dates);
  const sessionYearSet = buildSessionYearSet(selectedScope, sessionYears);
  const availableYears = collectYears(bills, research, pipelineBills, sessionYears);

  const filteredBills = bills.filter(
    (bill) => matchesSessionScope(bill, sessionYearSet) && matchesYearFilter(bill, selectedYear),
  );
  const filteredResearch = research.filter(
    (item) => matchesSessionScope(item, sessionYearSet) && matchesYearFilter(item, selectedYear),
  );
  const filteredPipelineBills = pipelineBills.filter(
    (bill) =>
      matchesSessionScope(bill, sessionYearSet, "last_action_date") &&
      matchesYearFilter(bill, selectedYear, "last_action_date"),
  );

  // Stage from processed_bills, keyed by bill_id and by number and session, so
  // a 2027 analysis never shows the stage of the 2026 bill with its number.
  const stages = indexProcessedBills(
    filteredPipelineBills.filter((pb) => pb.status),
    (pb) => pb.status,
  );

  // Separate research by status
  const published = filteredResearch.filter((r) => r.status === "published");
  const inProgress = filteredResearch.filter((r) => r.status === "in_progress");
  const planned = filteredResearch.filter((r) => r.status === "planned");

  // Sort by date (newest first)
  const sortByDate = (items) => [...items].sort((a, b) => (b.date || "").localeCompare(a.date || ""));

  // Separate state-specific from federal
  const stateSpecific = sortByDate(published.filter((r) => r.state === stateAbbr));
  const federal = sortByDate(published.filter((r) => r.state === "all" || (r.relevantStates && r.relevantStates.includes(stateAbbr))));
  const scopeOptions = [
    {
      id: CURRENT_SCOPE,
      label: "Current session",
      description: sessionYears.length
        ? `${state.session.dates}${state.session.carryover ? " • includes carryover years" : ""}`
        : "Uses the years covered by the current legislative session.",
    },
    {
      id: ALL_ACTIVITY_SCOPE,
      label: "All tracked activity",
      description: "Shows tracked bills and research across all available activity years.",
    },
  ];
  const activityHeading = selectedScope === CURRENT_SCOPE ? "Current Session Activity" : "Tracked Legislative Activity";
  const filterSummary = selectedYear === ALL_YEARS
    ? `Viewing ${selectedScope === CURRENT_SCOPE ? "session years" : "all available years"} for ${state.name}.`
    : `Viewing ${selectedYear} activity for ${state.name}.`;

  return (
    <div className="animate-fade-in">
      {/* Header */}
      <div className="state-panel-header" style={{
        padding: `${spacing.xl} ${spacing["2xl"]}`,
        backgroundColor: colors.background.secondary,
        borderRadius: `${spacing.radius["2xl"]} ${spacing.radius["2xl"]} 0 0`,
        border: `1px solid ${colors.border.light}`,
      }}>
        <h2 style={{
          margin: 0,
          color: colors.secondary[900],
          fontSize: typography.fontSize["2xl"],
          fontWeight: typography.fontWeight.bold,
          fontFamily: typography.fontFamily.primary,
          letterSpacing: "-0.02em",
        }}>{state.name}</h2>
        <div style={{ display: "flex", alignItems: "center", gap: spacing.sm, marginTop: spacing.sm, flexWrap: "wrap" }}>
          <span style={{
            display: "inline-flex",
            alignItems: "center",
            gap: spacing.xs,
            padding: `${spacing.xs} ${spacing.sm}`,
            borderRadius: spacing.radius.md,
            backgroundColor: colors.primary[50],
            color: colors.primary[700],
            fontSize: typography.fontSize.xs,
            fontFamily: typography.fontFamily.body,
            fontWeight: typography.fontWeight.medium,
          }}>
            <CalendarIcon />
            {state.session.dates}
          </span>
          {state.session.carryover !== undefined && (
            <span style={{
              display: "inline-flex",
              alignItems: "center",
              padding: `${spacing.xs} ${spacing.sm}`,
              borderRadius: spacing.radius.md,
              backgroundColor: state.session.carryover ? colors.green[50] : colors.red[50],
              color: state.session.carryover ? colors.green[700] : colors.red[700],
              fontSize: typography.fontSize.xs,
              fontFamily: typography.fontFamily.body,
              fontWeight: typography.fontWeight.medium,
            }}
            title={state.session.carryover ? "Bills from 2025 carry over to 2026" : "Bills do not carry over from 2025"}
            >
              {state.session.carryover ? "Carryover" : "No carryover"}
            </span>
          )}
        </div>
      </div>

      {/* Content */}
      <div className="state-panel-content" style={{
        padding: spacing["2xl"],
        backgroundColor: colors.white,
        borderRadius: `0 0 ${spacing.radius["2xl"]} ${spacing.radius["2xl"]}`,
        border: `1px solid ${colors.border.light}`,
        borderTop: "none",
      }}>
        <SessionFilterBar
          scopeLabel="Legislative Scope"
          scopeOptions={scopeOptions}
          selectedScope={selectedScope}
          onScopeChange={setSelectedScope}
          yearOptions={availableYears}
          selectedYear={selectedYear}
          onYearChange={setSelectedYear}
          summary={filterSummary}
        />

        {(filteredBills.length > 0 || (selectedScope === CURRENT_SCOPE && state.taxChanges?.length > 0)) && (
          <div style={{ marginBottom: spacing["2xl"] }}>
            <SectionHeader>{activityHeading}</SectionHeader>
            <div className="state-panel-activity-grid" style={{ display: "grid", gridTemplateColumns: filteredBills.length > 3 ? "1fr 1fr" : "1fr", gap: spacing.sm }}>
              {selectedScope === CURRENT_SCOPE && state.taxChanges?.map((change, i) => (
                <a
                  key={i}
                  href={change.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  style={{
                    display: "flex",
                    alignItems: "flex-start",
                    gap: spacing.md,
                    padding: spacing.md,
                    backgroundColor: `${colors.primary[600]}08`,
                    border: `1px solid ${colors.primary[600]}25`,
                    borderRadius: spacing.radius.lg,
                    textDecoration: "none",
                    transition: "background-color 0.15s ease",
                  }}
                  onMouseEnter={(e) => e.currentTarget.style.backgroundColor = `${colors.primary[600]}15`}
                  onMouseLeave={(e) => e.currentTarget.style.backgroundColor = `${colors.primary[600]}08`}
                >
                  <div style={{
                    flexShrink: 0,
                    width: "32px",
                    height: "32px",
                    borderRadius: "50%",
                    backgroundColor: `${colors.primary[600]}15`,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                  }}>
                    <span style={{ color: colors.primary[700], fontSize: typography.fontSize.xs, fontWeight: typography.fontWeight.bold }}>TAX</span>
                  </div>
                  <div style={{ flex: 1 }}>
                    <p style={{
                      margin: 0,
                      color: colors.secondary[900],
                      fontSize: typography.fontSize.sm,
                      fontWeight: typography.fontWeight.semibold,
                      fontFamily: typography.fontFamily.body,
                    }}>{change.change}</p>
                    <p style={{
                      margin: `${spacing.xs} 0 0`,
                      color: colors.text.secondary,
                      fontSize: typography.fontSize.xs,
                      fontFamily: typography.fontFamily.body,
                    }}>
                      Effective: {change.effective} • {change.impact}
                    </p>
                  </div>
                  <LinkIcon />
                </a>
              ))}
              {filteredBills.map((bill, i) => (
                <div
                  key={i}
                  onClick={() => {
                    if (bill.reformConfig) {
                      track("bill_clicked", { state_abbr: stateAbbr, bill_id: bill.bill, has_reform: true });
                      onBillSelect(bill.id);
                    }
                  }}
                  style={{
                    display: "flex",
                    alignItems: "flex-start",
                    gap: spacing.md,
                    padding: spacing.md,
                    backgroundColor: `${colors.primary[400]}15`,
                    border: `1px solid ${colors.primary[400]}30`,
                    borderRadius: spacing.radius.lg,
                    cursor: bill.reformConfig ? "pointer" : "default",
                    transition: "all 0.15s ease",
                  }}
                  onMouseEnter={(e) => {
                    if (bill.reformConfig) {
                      e.currentTarget.style.backgroundColor = `${colors.primary[400]}25`;
                      e.currentTarget.style.borderColor = colors.primary[400];
                    }
                  }}
                  onMouseLeave={(e) => {
                    if (bill.reformConfig) {
                      e.currentTarget.style.backgroundColor = `${colors.primary[400]}15`;
                      e.currentTarget.style.borderColor = `${colors.primary[400]}30`;
                    }
                  }}
                >
                  <div style={{
                    flexShrink: 0,
                    width: "32px",
                    height: "32px",
                    borderRadius: "50%",
                    backgroundColor: `${colors.primary[400]}25`,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    color: colors.primary[700],
                  }}>
                    <BillIcon />
                  </div>
                  <div style={{ flex: 1 }}>
                    <p style={{
                      margin: 0,
                      color: colors.secondary[900],
                      fontSize: typography.fontSize.sm,
                      fontWeight: typography.fontWeight.semibold,
                      fontFamily: typography.fontFamily.body,
                    }}>{bill.title}</p>
                    <p style={{
                      margin: `${spacing.xs} 0 0`,
                      color: colors.text.secondary,
                      fontSize: typography.fontSize.xs,
                      fontFamily: typography.fontFamily.body,
                      display: "flex",
                      alignItems: "center",
                      gap: spacing.xs,
                      flexWrap: "wrap",
                    }}>
                      {(() => {
                        // Look up legislative stage from pipeline data: by the
                        // bill the research row names, its ID, then its title's number.
                        const sessionYear = parseResearchId(bill.id)?.sessionYear ?? null;
                        const stage =
                          findProcessedValue(stages, bill.legiscanBillId, researchBillKey(bill.id)) ||
                          findProcessedValue(stages, null, billKey(stateAbbr, bill.bill, sessionYear));
                        return stage ? <StageBadge stage={stage} /> : null;
                      })()}
                      {bill.status !== 'Published' && (
                        <span style={{
                          display: "inline-block",
                          padding: `2px ${spacing.xs}`,
                          borderRadius: spacing.radius.sm,
                          fontSize: typography.fontSize.xs,
                          fontWeight: typography.fontWeight.medium,
                          backgroundColor: bill.status === 'enacted' ? `${colors.primary[600]}20` : `${colors.warning}20`,
                          color: bill.status === 'enacted' ? colors.primary[700] : "#B45309",
                        }}>
                          {bill.status}
                        </span>
                      )}
                      {bill.description && bill.description.length > 120
                        ? bill.description.slice(0, bill.description.lastIndexOf(' ', 120)) + '...'
                        : bill.description}
                    </p>
                    {bill.analysisUrl && (
                      <div style={{ marginTop: spacing.sm }}>
                        <a
                          href={bill.analysisUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                          onClick={(e) => e.stopPropagation()}
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: spacing.xs,
                            padding: `2px ${spacing.sm}`,
                            borderRadius: spacing.radius.sm,
                            backgroundColor: colors.primary[600],
                            color: colors.white,
                            fontSize: typography.fontSize.xs,
                            fontWeight: typography.fontWeight.medium,
                            textDecoration: "none",
                          }}
                        >
                          View Analysis
                        </a>
                      </div>
                    )}
                  </div>
                  {bill.reformConfig && (
                    <div style={{
                      display: "flex",
                      alignItems: "center",
                      gap: spacing.xs,
                      padding: `${spacing.xs} ${spacing.sm}`,
                      borderRadius: spacing.radius.md,
                      backgroundColor: colors.primary[50],
                      color: colors.primary[600],
                      fontSize: typography.fontSize.xs,
                      fontWeight: typography.fontWeight.medium,
                      flexShrink: 0,
                    }}>
                      <CalculatorIcon />
                      <span>View Analysis</span>
                    </div>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Tracked Bills from Pipeline */}
        <div style={{ marginBottom: spacing["2xl"] }}>
          <StateBillActivity
            stateAbbr={stateAbbr}
            onBillSelect={onBillSelect}
            sessionYearSet={sessionYearSet}
            selectedYear={selectedYear}
          />
        </div>

        {/* In Progress Research */}
        {inProgress.length > 0 && (
          <div style={{ marginBottom: spacing["2xl"] }}>
            <SectionHeader>Analysis In Progress</SectionHeader>
            <div style={{ display: "flex", flexDirection: "column", gap: spacing.md }}>
              {inProgress.map((item) => (
                <ResearchCard key={item.id} item={item} />
              ))}
            </div>
          </div>
        )}

        {/* State-Specific Research */}
        {stateSpecific.length > 0 && (
          <div style={{ marginBottom: spacing["2xl"] }}>
            <SectionHeader>Published Research</SectionHeader>
            <div style={{ display: "flex", flexDirection: "column", gap: spacing.md }}>
              {stateSpecific.map((item) => (
                <ResearchCard key={item.id} item={item} />
              ))}
            </div>
          </div>
        )}

        {/* Planned Research */}
        {planned.length > 0 && (
          <div style={{ marginBottom: spacing["2xl"] }}>
            <SectionHeader>Planned</SectionHeader>
            <div style={{ display: "flex", flexDirection: "column", gap: spacing.md }}>
              {planned.map((item) => (
                <ResearchCard key={item.id} item={item} />
              ))}
            </div>
          </div>
        )}

        {/* Federal Tools */}
        {federal.length > 0 && (
          <div style={{ marginBottom: spacing["2xl"] }}>
            <SectionHeader>Federal Tools</SectionHeader>
            <div style={{ display: "flex", flexDirection: "column", gap: spacing.md }}>
              {federal
                .filter((item) => item.federalToolOrder !== undefined)
                .sort((a, b) => a.federalToolOrder - b.federalToolOrder)
                .map((item) => (
                  <ResearchCard key={item.id} item={item} />
                ))}
            </div>
          </div>
        )}

        {/* No activity message */}
        {stateSpecific.length === 0 && inProgress.length === 0 && planned.length === 0 && federal.length === 0 && filteredPipelineBills.length === 0 && filteredBills.length === 0 && !(selectedScope === CURRENT_SCOPE && state.taxChanges?.length) && (
          <div style={{ textAlign: "center", padding: spacing["2xl"] }}>
            <p style={{
              margin: 0,
              color: colors.text.secondary,
              fontSize: typography.fontSize.sm,
              fontFamily: typography.fontFamily.body,
            }}>
              No tracked activity matches the selected session and year filters for {state.name}.
            </p>
            <p style={{
              margin: `${spacing.sm} 0 0`,
              color: colors.text.tertiary,
              fontSize: typography.fontSize.xs,
              fontFamily: typography.fontFamily.body,
            }}>
              Session window: {state.session.dates}
            </p>
          </div>
        )}

        {/* CTA */}
        <div style={{
          marginTop: spacing["2xl"],
          paddingTop: spacing["2xl"],
          borderTop: `1px solid ${colors.border.light}`,
        }}>
          <div style={{
            padding: spacing.lg,
            backgroundColor: colors.background.secondary,
            borderRadius: spacing.radius.xl,
          }}>
            <h4 style={{
              margin: `0 0 ${spacing.sm}`,
              color: colors.secondary[900],
              fontSize: typography.fontSize.base,
              fontWeight: typography.fontWeight.semibold,
              fontFamily: typography.fontFamily.primary,
            }}>
              Need analysis for {state.name}?
            </h4>
            <p style={{
              margin: `0 0 ${spacing.md}`,
              color: colors.text.secondary,
              fontSize: typography.fontSize.sm,
              fontFamily: typography.fontFamily.body,
            }}>
              We can model proposed tax changes and provide distributional analysis for your state&apos;s legislative session.
            </p>
            <a
              href={`mailto:hello@policyengine.org?subject=Analysis Request: ${state.name} Legislative Session`}
              className="btn-primary"
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: spacing.sm,
                padding: `${spacing.sm} ${spacing.lg}`,
                textDecoration: "none",
                borderRadius: spacing.radius.lg,
                fontSize: typography.fontSize.sm,
                fontWeight: typography.fontWeight.semibold,
                fontFamily: typography.fontFamily.primary,
              }}
            >
              Get in Contact
            </a>
          </div>
        </div>
      </div>
    </div>
  );
});

StatePanel.displayName = "StatePanel";

export default StatePanel;
