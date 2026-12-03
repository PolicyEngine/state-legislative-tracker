import { describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { useData } from "../context/DataContext";
import { colors } from "../designTokens";
import RedesignHome from "./RedesignHome";
import AggregateImpacts from "./reform/AggregateImpacts";
import KeyFacts from "./reform/KeyFacts";

vi.mock("../context/DataContext", () => ({ useData: vi.fn() }));
vi.mock("./BillActivityFeed", () => ({
  useProcessedBills: () => ({ bills: [], loading: false }),
}));

const impact = {
  computed: true,
  povertyImpact: { baselineRate: 0.1, reformRate: 0.09, change: -0.01, percentChange: -10 },
  childPovertyImpact: { baselineRate: 0.2, reformRate: 0.18, change: -0.02, percentChange: -10 },
};

describe("Poverty rate changes", () => {
  it("shows signed percentage points on both aggregate tiles", () => {
    const { container } = render(<AggregateImpacts impacts={impact} />);

    expect(screen.getByText("-1.0 pp")).toHaveStyle({ color: colors.primary[600] });
    expect(screen.getByText("-2.0 pp")).toBeInTheDocument();
    expect(container).not.toHaveTextContent(/-10(?:\.0)?%/);
  });

  it("falls back to rates for a small increase and uses the stored change for zero", () => {
    render(<AggregateImpacts impacts={{
      ...impact,
      povertyImpact: { baselineRate: 0.1, reformRate: 0.10001, percentChange: 0 },
      childPovertyImpact: { ...impact.childPovertyImpact, change: 0 },
    }} />);

    expect(screen.getByText("+0.001 pp")).toHaveStyle({ color: colors.red[600] });
    expect(screen.getByText("No change")).toHaveStyle({ color: colors.secondary[900] });
  });

  it("shows both key facts when child poverty changes by more than 1.5 times as many points", () => {
    const { container } = render(<KeyFacts impact={impact} />);

    expect(screen.getByText("Reduces poverty by").parentElement).toHaveTextContent("Reduces poverty by 1.0 pp");
    expect(screen.getByText("Reduces child poverty by").parentElement).toHaveTextContent("Reduces child poverty by 2.0 pp");
    expect(container).not.toHaveTextContent(/10(?:\.0)?%/);
  });

  it("omits the child poverty fact when only the relative difference is large", () => {
    render(<KeyFacts impact={{
      ...impact,
      childPovertyImpact: { baselineRate: 0.04, reformRate: 0.0275, change: -0.0125, percentChange: -31.25 },
    }} />);

    expect(screen.getByText("1.0 pp")).toBeInTheDocument();
    expect(screen.queryByText(/child poverty by/)).not.toBeInTheDocument();
  });

  it("shows the latest year's change in percentage points on the home page", () => {
    const bill = { id: "us-hr1", state: "US", type: "bill", title: "Test bill" };
    useData.mockReturnValue({
      research: [bill],
      reformImpacts: {
        [bill.id]: { ...impact, impactsByYear: { 2026: impact, 2027: { povertyImpact: impact.childPovertyImpact } } },
      },
      loading: false,
    });
    render(<RedesignHome />);

    const row = within(screen.getByRole("link", { name: /Test bill/ }));
    expect(row.getByText("↓ poverty 2.0 pp")).toHaveStyle({ color: colors.primary[700] });
    expect(row.queryByText(/poverty.*10(?:\.00)?%/)).not.toBeInTheDocument();
  });
});
