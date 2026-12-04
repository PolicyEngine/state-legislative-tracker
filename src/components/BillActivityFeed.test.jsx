import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

// processed_bills rows the mocked Supabase query returns, and research rows.
let mockBills = [];
let mockResearch = [];
vi.mock("../lib/supabase", () => {
  const query = {
    select: () => query,
    gt: () => query,
    is: () => query,
    order: () => query,
    eq: () => query,
    then: (resolve) => resolve({ data: mockBills, error: null }),
  };
  return { supabase: { from: () => query } };
});
vi.mock("../context/DataContext", () => ({
  useData: () => ({ research: mockResearch, statesWithBills: { KY: 1 } }),
}));

import { RecentActivitySidebar, StateBillActivity } from "./BillActivityFeed";

// KY HB 1 in two sessions: same number, different bills.
const KY_HB1_2026 = {
  bill_id: 101, state: "KY", bill_number: "HB 1", session_name: "2026RS",
  title: "2026 income tax rate cut", status: "Signed into Law",
  last_action_date: "2026-03-20", confidence_score: 80,
};
const KY_HB1_2027 = {
  bill_id: 202, state: "KY", bill_number: "HB 1", session_name: "2027RS",
  title: "2027 income tax rate cut", status: "Introduced",
  last_action_date: "2027-01-07", confidence_score: 80,
};
const analysis = (id) => ({ id, type: "bill", status: "published", state: "KY" });

beforeEach(() => {
  mockBills = [KY_HB1_2027, KY_HB1_2026];
  mockResearch = [];
});

describe("StateBillActivity", () => {
  it("lists the 2027 KY HB 1 as unanalyzed when only the 2026 bill has research", async () => {
    mockResearch = [analysis("ky-hb1")];
    render(<StateBillActivity stateAbbr="KY" />);
    expect(await screen.findByText("Bills Being Tracked (1)")).toBeInTheDocument();
    expect(screen.getByText("2027 income tax rate cut")).toBeInTheDocument();
    expect(screen.queryByText("2026 income tax rate cut")).not.toBeInTheDocument();
  });
});

describe("RecentActivitySidebar", () => {
  it("shows only the 2026 KY HB 1 as analyzed and opens its analysis", async () => {
    mockResearch = [analysis("ky-hb1")];
    const onBillSelect = vi.fn();
    render(<RecentActivitySidebar onBillSelect={onBillSelect} />);
    fireEvent.click(await screen.findByText("2026 income tax rate cut"));
    expect(onBillSelect).toHaveBeenCalledWith("KY", "ky-hb1");
    expect(screen.queryByText("2027 income tax rate cut")).not.toBeInTheDocument();
  });

  it("opens each session's own analysis when both exist", async () => {
    mockResearch = [analysis("ky-hb1-2027"), analysis("ky-hb1")];
    const onBillSelect = vi.fn();
    render(<RecentActivitySidebar onBillSelect={onBillSelect} />);
    fireEvent.click(await screen.findByText("2027 income tax rate cut"));
    expect(onBillSelect).toHaveBeenLastCalledWith("KY", "ky-hb1-2027");
    fireEvent.click(screen.getByText("2026 income tax rate cut"));
    expect(onBillSelect).toHaveBeenLastCalledWith("KY", "ky-hb1");
  });
});

// KY HB 1 from the 2027 first special session: numbered from 1 again.
const KY_HB1_2027_S1 = {
  bill_id: 303, state: "KY", bill_number: "HB 1", session_name: "2027S1",
  title: "2027 special session rate cut", status: "Introduced",
  last_action_date: "2027-06-02", confidence_score: 80,
};

describe("special sessions", () => {
  beforeEach(() => {
    mockBills = [KY_HB1_2027_S1, KY_HB1_2027];
  });

  it("lists the special-session KY HB 1 as unanalyzed when only the regular bill has research", async () => {
    mockResearch = [analysis("ky-hb1-2027")];
    render(<StateBillActivity stateAbbr="KY" />);
    expect(await screen.findByText("Bills Being Tracked (1)")).toBeInTheDocument();
    expect(screen.getByText("2027 special session rate cut")).toBeInTheDocument();
    expect(screen.queryByText("2027 income tax rate cut")).not.toBeInTheDocument();
  });

  it("opens each session's own analysis", async () => {
    mockResearch = [analysis("ky-hb1-2027"), analysis("ky-hb1-2027s1")];
    const onBillSelect = vi.fn();
    render(<RecentActivitySidebar onBillSelect={onBillSelect} />);
    fireEvent.click(await screen.findByText("2027 special session rate cut"));
    expect(onBillSelect).toHaveBeenLastCalledWith("KY", "ky-hb1-2027s1");
    fireEvent.click(screen.getByText("2027 income tax rate cut"));
    expect(onBillSelect).toHaveBeenLastCalledWith("KY", "ky-hb1-2027");
  });
});
