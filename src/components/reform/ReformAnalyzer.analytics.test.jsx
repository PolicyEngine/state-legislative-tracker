import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const { track } = vi.hoisted(() => ({ track: vi.fn() }));

vi.mock("../../context/DataContext", () => ({ useData: () => ({ getImpact: () => null }) }));
vi.mock("../../lib/analytics", () => ({ track }));
vi.mock("./BillOverview", () => ({ default: () => null }));
vi.mock("./AggregateImpacts", () => ({ default: () => null }));
vi.mock("./DistrictMap", () => ({ default: () => null }));

const REFORM_CONFIG = {
  id: "ut-example",
  label: "Utah example reform",
  reform: { "gov.states.ut.tax.income.rate": { 2026: 0.04 } },
};

beforeEach(() => {
  track.mockClear();
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            status: "ok",
            message: null,
            result: { households: { household: { household_net_income: { 2026: 45000 } } } },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    ),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ReformAnalyzer's household_calculated event", () => {
  it("given a calculation then the event carries the state, the bill and the year only", async () => {
    // Given
    const { default: ReformAnalyzer } = await import("./ReformAnalyzer");
    render(<ReformAnalyzer reformConfig={REFORM_CONFIG} stateAbbr="UT" bill={null} />);
    fireEvent.click(screen.getByRole("button", { name: /Your Household/ }));

    // When
    fireEvent.click(screen.getByRole("button", { name: /^Calculat/ }));
    await waitFor(() => expect(screen.getAllByText("$45,000").length).toBeGreaterThan(0));

    // Then
    const events = track.mock.calls.filter(([name]) => name === "household_calculated");
    expect(events).toEqual([
      ["household_calculated", { state_abbr: "UT", reform_id: "ut-example", year: "2026" }],
    ]);
  });
});
